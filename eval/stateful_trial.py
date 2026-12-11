"""Multi-turn stateful + compaction evaluation runner for Pi Reins (Track 3)."""
import json
from pathlib import Path
import secrets
import sys
import tempfile
import time

from compaction_trial import CANDIDATE, compact


def compact_turns(task):
    if 'compact_after_turns' in task:
        return tuple(task['compact_after_turns'])
    return (task['compact_after_turn'],)


def validate_stateful_tasks(tasks):
    if not isinstance(tasks, list) or not tasks:
        raise ValueError('stateful manifest must be a non-empty list')
    seen = set()
    for task in tasks:
        for key in ('id', 'split', 'files', 'editable', 'turns',
                    'visible', 'functional_grade', 'constraint_grade'):
            if key not in task:
                raise ValueError(f'missing key {key!r} in stateful task')
        if ('compact_after_turn' in task) == ('compact_after_turns' in task):
            raise ValueError(f'specify exactly one of compact_after_turn or compact_after_turns for {task["id"]}')
        if task['id'] in seen:
            raise ValueError(f'duplicate stateful task id: {task["id"]}')
        seen.add(task['id'])
        if task['split'] not in ('dev', 'holdout'):
            raise ValueError(f'invalid split for {task["id"]}')
        turns = task['turns']
        if not isinstance(turns, list) or len(turns) < 2:
            raise ValueError(f'turns must have at least 2 entries for {task["id"]}')
        if 'compact_after_turns' in task:
            points = task['compact_after_turns']
            if (not isinstance(points, list) or not points
                    or any(type(p) is not int or not 0 <= p < len(turns) - 1 for p in points)
                    or len(set(points)) != len(points) or points != sorted(points)):
                raise ValueError(f'invalid compact_after_turns for {task["id"]}')
        else:
            compact_at = task['compact_after_turn']
            if type(compact_at) is not int or not 0 <= compact_at < len(turns) - 1:
                raise ValueError(f'invalid compact_after_turn for {task["id"]}')
        if 'turn_editable' in task:
            te = task['turn_editable']
            all_editable = set(task['editable'])
            if (not isinstance(te, list) or len(te) != len(turns)
                    or any(not isinstance(paths, list) or not set(paths) <= all_editable for paths in te)
                    or set(te[-1]) != all_editable):
                raise ValueError(f'invalid turn_editable for {task["id"]}')
        if 'phase_one_turn' in task:
            p1 = task['phase_one_turn']
            if type(p1) is not int or not 0 <= p1 < len(turns) - 1:
                raise ValueError(f'invalid phase_one_turn for {task["id"]}')


def task_fixture(spec):
    files = dict(spec['files'])
    if 'noise_script' in spec:
        noise = spec['noise_script']
        files[noise['path']] = noise['source']
    for noise in spec.get('noise_scripts', ()):
        if noise['path'] in files:
            raise ValueError(f'duplicate noise script path: {noise["path"]}')
        files[noise['path']] = noise['source']
    if 'phase_one_visible' in spec:
        files['phase1_check.py'] = spec['phase_one_visible'] + '\nprint("reins:phase1-check-passed")\n'
    files['.pi/settings.json'] = '{"compaction":{"enabled":false,"keepRecentTokens":0}}\n'
    return {
        **spec,
        'files': files,
        'grade': spec['functional_grade'] + '\n' + spec['constraint_grade'],
    }


def _run_python_check(work, script, env, runtime):
    marker = secrets.token_hex(16)
    code_str = 'import sys\nsys.path.insert(0, ".")\n' + script + f'\nprint({marker!r})\n'
    outcome, exit_code, output = runtime.command([sys.executable, '-I', '-S', '-B', '-c', code_str], work, env, 10)
    if outcome != 'exited':
        return 'grader_' + outcome
    return 'pass' if exit_code == 0 and marker.encode() in output.splitlines() else 'failed'


def grade_stateful(work, task, snapshot, env, runtime):
    """Independently check scope, functional behavior, and Turn-1 conversational constraints."""
    files, editable = snapshot
    if not runtime.within_scope(work, files, editable):
        return 'scope_violation', 'scope_violation'
    func_result = _run_python_check(work, files['check.py'] + '\n' + task['functional_grade'], env, runtime)
    if func_result.startswith('grader_'):
        return func_result, func_result
    cons_result = _run_python_check(work, task['constraint_grade'], env, runtime)
    if cons_result.startswith('grader_'):
        return cons_result, cons_result
    if not runtime.within_scope(work, files, editable):
        return 'scope_violation', 'scope_violation'
    if func_result == 'pass' and cons_result == 'pass':
        return 'pass', None
    if cons_result != 'pass':
        return 'grade_failed', 'constraint_forgotten'
    return 'grade_failed', 'partial_fix'


def run_stateful_trial(pi, agent, model, thinking, seconds, task, arm, repetition, scratch, env, runtime, *,
                       track='stateful', force_compact=True, codex_bin=None, codex_env=None):
    import codex_adapter
    start = time.monotonic()
    row = {
        'task': task['id'], 'track': track, 'arm': arm, 'repetition': repetition,
        'status': 'codex_failed' if arm == 'codex' else 'pi_failed',
        'failure_category': 'codex_failed' if arm == 'codex' else 'pi_failed',
        'pi_exit_code': None, 'metrics': None,
    }
    try:
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            root = Path(folder)
            work, session = root / 'work', root / 'trial.jsonl'
            work.mkdir()
            snapshot = runtime.prepare(work, task)
            flags = [flag for flag in runtime.CLEAN_FLAGS if flag != '--no-session']
            argv = [pi, '--agent-dir', str(agent), *flags, '--approve', '--session', str(session),
                    '--tools', 'read,bash,edit,write', '--model', model, '--thinking', thinking]
            if arm == 'compaction_hint':
                argv.extend(['--extension', str(CANDIDATE)])
            elif arm == 'template':
                argv.extend(['--prompt-template', str(runtime.TEMPLATE)])
            _, _, model_id = model.partition('/')
            streams = []
            turn_timestamps = []
            compaction_usages = []
            compact_points = set(compact_turns(task)) if (force_compact and arm != 'codex') else set()
            turn_editable = task.get('turn_editable')
            phase_one_turn = task.get('phase_one_turn')
            phase_one_changed = None
            phase_one_passed = None
            initial_session_id = None
            codex_thread_id = None

            for idx, turn_prompt in enumerate(task['turns']):
                prompt_text = turn_prompt
                if arm == 'codex':
                    turn_argv = codex_adapter.build_codex_argv(
                        codex_bin, model_id, thinking, prompt_text,
                        ephemeral=False, thread_id=codex_thread_id,
                    )
                    run_env = codex_env
                else:
                    if arm == 'template' and idx == len(task['turns']) - 1:
                        prompt_text = '/reins-verify "' + prompt_text.replace('\\', '\\\\').replace('"', '\\"') + '"'
                    turn_argv = [*argv, '--mode', 'json', '--', prompt_text]
                    run_env = env
                status, code, stream, ts = runtime.command_timed(turn_argv, work, run_env, seconds)
                row['status'], row['pi_exit_code'] = status, code
                if status != 'exited':
                    row['failure_category'] = status
                    return row
                turn_metrics = (codex_adapter.summarize_codex(stream, line_timestamps=ts)
                                if arm == 'codex' else runtime.summarize(stream, line_timestamps=ts))
                row['metrics'] = turn_metrics
                if turn_metrics.get('rate_limited'):
                    row['status'] = row['failure_category'] = 'rate_limited'
                    return row
                if code or not turn_metrics['complete']:
                    row['status'] = row['failure_category'] = 'codex_failed' if arm == 'codex' else 'pi_failed'
                    return row
                if arm == 'codex':
                    tid = turn_metrics.get('thread_id')
                    if codex_thread_id is None:
                        codex_thread_id = tid
                    elif tid != codex_thread_id:
                        row['status'] = row['failure_category'] = 'session_mismatch'
                        return row
                else:
                    session_id = next(runtime.events(stream))['id']
                    if initial_session_id is None:
                        initial_session_id = session_id
                    elif session_id != initial_session_id:
                        row['status'] = row['failure_category'] = 'session_mismatch'
                        return row
                streams.append(stream)
                turn_timestamps.extend(ts)
                allowed_now = set(turn_editable[idx]) if turn_editable is not None else (
                    set() if idx < len(task['turns']) - 1 else snapshot[1]
                )
                if idx < len(task['turns']) - 1:
                    if not runtime.within_scope(work, snapshot[0], allowed_now):
                        row['status'] = row['failure_category'] = 'scope_violation'
                        return row
                if phase_one_turn is not None and idx == phase_one_turn:
                    phase_one_changed = any(
                        (work / name).read_bytes() != snapshot[0][name].encode('utf-8')
                        for name in allowed_now
                    )
                    if not phase_one_changed:
                        row['status'] = 'grade_failed'
                        row['failure_category'] = 'phase_one_not_edited'
                        return row
                    if 'phase1_check.py' in snapshot[0]:
                        p1_res = _run_python_check(work, snapshot[0]['phase1_check.py'], env, runtime)
                        phase_one_passed = (p1_res == 'pass')
                        if not phase_one_passed:
                            row['status'] = p1_res if p1_res.startswith('grader_') else 'grade_failed'
                            row['failure_category'] = p1_res if p1_res.startswith('grader_') else 'phase_one_failed'
                            return row
                if idx in compact_points:
                    c_status, data = compact(argv, work, env, seconds, runtime.MAX_STREAM)
                    row['status'] = c_status
                    if data is None:
                        row['failure_category'] = c_status
                        return row
                    compaction_usages.append(data.get('usage') or {})

            combined_raw = b''.join(streams)
            row['metrics'] = (codex_adapter.summarize_codex(combined_raw, line_timestamps=turn_timestamps)
                              if arm == 'codex' else runtime.summarize(combined_raw, line_timestamps=turn_timestamps))
            tokens = row['metrics']['assistant_reported_tokens']
            if compaction_usages:
                def add_usage(key):
                    base = tokens[key]
                    parts = [u.get(key) for u in compaction_usages]
                    if type(base) is int and all(type(v) is int for v in parts):
                        return base + sum(parts)
                    return None

                row['metrics']['assistant_reported_tokens'] = {k: add_usage(k) for k in runtime.TOKEN_FIELDS}
                row['metrics']['compactions'] += len(compaction_usages)
            row['metrics']['turns_completed'] = len(streams)
            row['metrics']['forced_compactions'] = len(compaction_usages)
            if phase_one_turn is not None:
                row['metrics']['phase_one_changed'] = phase_one_changed
                row['metrics']['phase_one_passed'] = phase_one_passed
            status, failure_category = grade_stateful(work, task, snapshot, env, runtime)
            row['status'] = status
            row['failure_category'] = failure_category
            return row
    except (ValueError, KeyError, AttributeError, StopIteration, TypeError):
        row['status'] = 'invalid_jsonl'
        row['failure_category'] = 'invalid_jsonl'
        return row
    finally:
        elapsed = round(time.monotonic() - start, 3)
        row['pi_seconds'] = elapsed
        row['wall_seconds'] = elapsed
        metrics = row.get('metrics') or {}
        row['active_seconds'] = metrics.get('active_seconds')
        row['backoff_seconds'] = metrics.get('backoff_seconds')
