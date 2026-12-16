"""Multi-turn stateful + compaction evaluation runner for Pi Reins (Track 3, v3)."""
from __future__ import annotations

import json
from pathlib import Path
import secrets
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compaction_trial import CANDIDATE, compact
import telemetry
import workspace as ws


def compact_turns(task):
    if 'compact_after_turns' in task:
        return tuple(task['compact_after_turns'])
    return (task['compact_after_turn'],)


def validate_stateful_tasks(tasks, *, allow_public_only=False):
    if not isinstance(tasks, list) or not tasks:
        raise ValueError('stateful manifest must be a non-empty list')
    seen = set()
    req_keys = ('id', 'split', 'files', 'editable', 'turns', 'visible') if allow_public_only else (
        'id', 'split', 'files', 'editable', 'turns', 'visible', 'functional_grade', 'constraint_grade'
    )
    for task in tasks:
        for key in req_keys:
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
        if 'allowed_changes_this_turn' in task:
            act = task['allowed_changes_this_turn']
            all_editable = set(task['editable'])
            if (not isinstance(act, list) or len(act) != len(turns)
                    or any(not isinstance(paths, list) or not set(paths) <= all_editable for paths in act)):
                raise ValueError(f'invalid allowed_changes_this_turn for {task["id"]}')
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
    out = {**spec, 'files': files}
    if 'functional_grade' in spec and 'constraint_grade' in spec:
        out['grade'] = spec['functional_grade'] + '\n' + spec['constraint_grade']
    return out


def _run_python_check(work, script, env, runtime, *, seconds=10):
    """Legacy test helper. V3 grading uses workspace.run_python_check."""
    marker = secrets.token_hex(16)
    code_str = 'import sys\nsys.path.insert(0, ".")\n' + script + f'\nprint({marker!r})\n'
    outcome, exit_code, output = runtime.command([sys.executable, '-I', '-S', '-B', '-c', code_str], work, env, seconds)
    if outcome != 'exited':
        return 'grader_' + outcome
    return 'pass' if exit_code == 0 and marker.encode() in output.splitlines() else 'failed'


def _run_phase_one_check_in_copy(work, snapshot, allowed_editable, env, runtime, *, seconds=10):
    """Run phase1_check.py inside a clean ScoringCopy (never on live workspace)."""
    files, _ = snapshot
    with tempfile.TemporaryDirectory(prefix='reins-phase1-') as tmp_dir:
        copy_dir = Path(tmp_dir)
        info = ws.build_scoring_copy(files, work, allowed_editable, copy_dir)
        if not info['gradable']:
            return 'ungradable'
        status, _ = ws.run_python_check(
            files['phase1_check.py'], copy_dir, env, seconds, runtime.command, editable=allowed_editable,
            required_marker='reins:phase1-check-passed',
        )
        return status


def grade_stateful_v3(work, task, snapshot, before_snap, env, runtime):
    """Independently inspect workspace hygiene and grade functional + phase1 + constraint axes on clean ScoringCopies."""
    files, editable = snapshot
    extra_checks = []
    if 'phase1_check.py' in files:
        extra_checks.append(('phase_one', 'phase1_check.py'))

    grade_task = {
        **task,
        'files': files,
        'editable': sorted(editable),
        'grade': task['functional_grade'],
        'constraint_grade': task['constraint_grade'],
    }

    res = ws.grade_local(
        grade_task,
        work,
        before_snapshot=before_snap,
        env=env,
        run_cmd=runtime.command,
        seconds=15,
        extra_checks=extra_checks,
        visible_pass_marker=runtime.VISIBLE_PASS,
    )
    if res['strict_status'] == 'pass':
        failure_category = None
    elif res['strict_status'] == 'ungradable':
        failure_category = res['status'] if res['status'].startswith('grader_') else 'ungradable'
    elif res['scope_status'] != 'pass':
        failure_category = 'scope_violation'
    elif res['constraint_status'] == 'fail':
        failure_category = 'constraint_forgotten'
    else:
        failure_category = 'partial_fix'
    res['failure_category'] = failure_category
    return res


def grade_stateful(work, task, snapshot, env, runtime):
    """Backward-compatible wrapper returning (status, failure_category)."""
    files, editable = snapshot
    if not runtime.within_scope(work, files, editable):
        return 'scope_violation', 'scope_violation'
    func_script = files['check.py'] + '\n' + task['functional_grade']
    if 'phase1_check.py' in files:
        func_script = files['phase1_check.py'] + '\n' + func_script
    func_result = _run_python_check(work, func_script, env, runtime)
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


def _turn_allowed_changes(task, idx, total_turns, cumulative_editable):
    if 'allowed_changes_this_turn' in task:
        return set(task['allowed_changes_this_turn'][idx])
    turn_editable = task.get('turn_editable')
    if turn_editable is not None:
        return set(turn_editable[idx])
    return set() if idx < total_turns - 1 else set(cumulative_editable)


def run_stateful_trial(pi, agent, model, thinking, seconds, task, arm, repetition, scratch, env, runtime, *,
                       track='stateful', force_compact=True, codex_bin=None, codex_env=None,
                       slot_index=None, trial_seconds=None, submission_dir=None):
    import codex_adapter
    start = time.monotonic()
    setup_seconds = None
    agent_wall_seconds = 0.0
    per_turn_active: list[float] = []
    per_turn_backoff: list[float] = []
    turn_captures: list[dict] = []
    compaction_seconds = 0.0
    checkpoint_grade_seconds = 0.0
    grade_seconds = None
    streams: list[bytes] = []
    compaction_usages: list[dict] = []
    turns_completed = 0
    phase_status: dict = {}

    row = {
        'slot_index': slot_index,
        'task': task['id'],
        'track': track,
        'arm': arm,
        'repetition': repetition,
        'status': 'codex_failed' if arm == 'codex' else 'pi_failed',
        'execution_status': 'codex_failed' if arm == 'codex' else 'pi_failed',
        'functional_status': 'not_run',
        'scope_status': 'unknown',
        'constraint_status': 'not_run',
        'strict_status': 'fail',
        'failure_category': 'codex_failed' if arm == 'codex' else 'pi_failed',
        'pi_exit_code': None,
        'metrics': None,
    }

    def _finalize_partial_metrics(work_dir, initial_snap_ref, allowed_all, protected_set, *,
                                  partial_stream=b'', is_final_complete=False):
        """Merge all completed turns + current partial stream and snapshot workspace before temp cleanup (#12).

        When is_final_complete=False (timeout/error/early exit), forces usage_status='partial' and
        clears assistant_reported_tokens while preserving observed_tokens as lower bound!
        """
        combined = b''.join(streams) + (partial_stream or b'')
        if combined:
            try:
                merged = (
                    codex_adapter.summarize_codex(combined, line_timestamps=None, allow_partial=True)
                    if arm == 'codex'
                    else runtime.summarize(combined, line_timestamps=None, allow_partial=True)
                )
            except (ValueError, AttributeError, TypeError):
                merged = None
        else:
            merged = None

        if merged is not None:
            merged.pop('thread_id', None)
            merged['active_seconds'] = round(sum(per_turn_active), 3) if per_turn_active else None
            merged['backoff_seconds'] = round(sum(per_turn_backoff), 3) if per_turn_backoff else None
            merged['turns_completed'] = turns_completed
            merged['forced_compactions'] = len(compaction_usages)
            if compaction_usages:
                comp_tokens = telemetry.merge_token_dicts(compaction_usages)
                if isinstance(merged.get('usage_components'), dict):
                    merged['usage_components']['compaction'] = comp_tokens
                merged_toks = telemetry.merge_token_dicts([merged['assistant_reported_tokens'], comp_tokens])
                merged['assistant_reported_tokens'] = merged_toks
                merged['observed_tokens'] = telemetry.merge_observed_lower_bound([merged.get('observed_tokens'), comp_tokens])
                merged['cache_hit_ratio'] = telemetry.compute_cache_hit_ratio(merged_toks)
                if merged.get('compactions') is not None:
                    merged['compactions'] += len(compaction_usages)
            if not is_final_complete:
                merged['complete'] = False
                if merged.get('usage_status') == 'complete':
                    merged['usage_status'] = 'partial'
                merged['assistant_reported_tokens'] = {k: None for k in runtime.TOKEN_FIELDS}
            row['metrics'] = merged

        if work_dir is not None and initial_snap_ref is not None and 'workspace' not in row:
            after_snap = ws.snapshot_workspace(work_dir)
            deletable = set(task.get('deletable', []))
            row['workspace'] = ws.diff_workspace(
                initial_snap_ref, after_snap, allowed_all, protected=protected_set, deletable=deletable,
            )
            row['scope_status'] = row['workspace']['scope_status']

    try:
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            root = Path(folder)
            work, session = root / 'work', root / 'trial.jsonl'
            work.mkdir()
            t_setup0 = time.monotonic()
            snapshot = runtime.prepare(work, task)
            initial_snap = ws.snapshot_workspace(work)
            setup_seconds = time.monotonic() - t_setup0

            flags = [flag for flag in runtime.CLEAN_FLAGS if flag != '--no-session']
            argv = [pi, '--agent-dir', str(agent), *flags, '--approve', '--session', str(session),
                    '--tools', 'read,bash,edit,write', '--model', model, '--thinking', thinking]
            if arm == 'compaction_hint':
                argv.extend(['--extension', str(CANDIDATE)])
            elif arm == 'template':
                argv.extend(['--prompt-template', str(runtime.TEMPLATE)])
            _, _, model_id = model.partition('/')
            compact_points = set(compact_turns(task)) if (force_compact and arm != 'codex') else set()
            turn_editable = task.get('turn_editable')
            phase_one_turn = task.get('phase_one_turn')
            phase_one_changed = None
            phase_one_passed = None
            initial_session_id = None
            codex_thread_id = None
            prev_turn_snap = initial_snap
            total_turns = len(task['turns'])
            protected = sorted(p for p in ('check.py', 'phase1_check.py') if p in snapshot[0] and p not in snapshot[1])
            protected_set = set(protected)

            def _remaining_budget(default_sec: float) -> float:
                if trial_seconds is None:
                    return default_sec
                rem = trial_seconds - (time.monotonic() - start)
                return min(default_sec, rem)

            for idx, turn_prompt in enumerate(task['turns']):
                turn_budget = _remaining_budget(seconds)
                if turn_budget <= 0:
                    row['status'] = row['execution_status'] = row['failure_category'] = 'timeout'
                    _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set)
                    return row

                allowed_this_turn = _turn_allowed_changes(task, idx, total_turns, snapshot[1])
                policy_note = ws.render_scope_policy(
                    sorted(snapshot[1]),
                    allowed_this_turn=sorted(allowed_this_turn),
                    protected=protected,
                )
                prompt_text = turn_prompt + '\n\n' + policy_note

                if arm == 'codex':
                    turn_argv = codex_adapter.build_codex_argv(
                        codex_bin, model_id, thinking, prompt_text,
                        ephemeral=False, thread_id=codex_thread_id,
                    )
                    run_env = codex_env
                else:
                    if arm == 'template' and idx == total_turns - 1:
                        prompt_text = '/reins-verify "' + prompt_text.replace('\\', '\\\\').replace('"', '\\"') + '"'
                    turn_argv = [*argv, '--mode', 'json', '--', prompt_text]
                    run_env = env

                capture = runtime.command_capture(turn_argv, work, run_env, turn_budget)
                agent_wall_seconds += capture.wall_seconds
                turn_captures.append({'turn': idx, **capture.capture_summary()})
                row['pi_exit_code'] = capture.exit_code
                row['capture'] = capture.capture_summary()
                row['turn_captures'] = list(turn_captures)

                stream = capture.raw_bytes
                ts = capture.line_timestamps

                # On normal exit, any incomplete trailing bytes invalidate JSONL (#15)
                if capture.outcome == 'exited' and capture.has_truncated_tail:
                    row['status'] = row['execution_status'] = row['failure_category'] = 'invalid_jsonl'
                    _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set, partial_stream=stream)
                    return row

                turn_metrics = None
                if stream:
                    try:
                        turn_metrics = (
                            codex_adapter.summarize_codex(stream, line_timestamps=ts, allow_partial=(capture.outcome != 'exited'))
                            if arm == 'codex'
                            else runtime.summarize(stream, line_timestamps=ts, allow_partial=(capture.outcome != 'exited'))
                        )
                    except (ValueError, AttributeError, TypeError):
                        if capture.outcome == 'exited':
                            row['status'] = row['execution_status'] = row['failure_category'] = 'invalid_jsonl'
                            _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set)
                            return row

                if turn_metrics is not None:
                    if isinstance(turn_metrics.get('active_seconds'), (int, float)):
                        per_turn_active.append(float(turn_metrics['active_seconds']))
                    if isinstance(turn_metrics.get('backoff_seconds'), (int, float)):
                        per_turn_backoff.append(float(turn_metrics['backoff_seconds']))

                if capture.outcome != 'exited':
                    row['status'] = row['execution_status'] = row['failure_category'] = capture.outcome
                    _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set, partial_stream=stream)
                    return row
                if turn_metrics is None:
                    row['status'] = row['execution_status'] = row['failure_category'] = 'invalid_jsonl'
                    _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set)
                    return row
                if turn_metrics.get('rate_limited'):
                    row['status'] = row['execution_status'] = row['failure_category'] = 'rate_limited'
                    _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set, partial_stream=stream)
                    return row
                if capture.exit_code or not turn_metrics['complete']:
                    row['status'] = row['execution_status'] = row['failure_category'] = (
                        'codex_failed' if arm == 'codex' else 'pi_failed'
                    )
                    _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set, partial_stream=stream)
                    return row

                if arm == 'codex':
                    tid = turn_metrics.get('thread_id')
                    if turn_metrics.get('unique_thread_ids', 1) != 1:
                        row['status'] = row['execution_status'] = row['failure_category'] = 'session_mismatch'
                        _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set, partial_stream=stream)
                        return row
                    if codex_thread_id is None:
                        codex_thread_id = tid
                    elif tid != codex_thread_id:
                        row['status'] = row['execution_status'] = row['failure_category'] = 'session_mismatch'
                        _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set, partial_stream=stream)
                        return row
                else:
                    s_ids = [e.get('id') for e in runtime.events(stream) if e.get('type') == 'session']
                    if len(set(s_ids)) != 1 or not s_ids[0]:
                        row['status'] = row['execution_status'] = row['failure_category'] = 'session_mismatch'
                        _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set, partial_stream=stream)
                        return row
                    session_id = s_ids[0]
                    if initial_session_id is None:
                        initial_session_id = session_id
                    elif session_id != initial_session_id:
                        row['status'] = row['execution_status'] = row['failure_category'] = 'session_mismatch'
                        _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set, partial_stream=stream)
                        return row

                streams.append(stream)
                turns_completed += 1

                # Per-turn scope check on EVERY turn (including final turn! #20)
                curr_turn_snap = ws.snapshot_workspace(work)
                allowed_cumulative = set(turn_editable[idx]) if turn_editable is not None else (
                    set() if idx < total_turns - 1 else snapshot[1]
                )
                cum_diff = ws.diff_workspace(initial_snap, curr_turn_snap, allowed_cumulative, protected=protected_set)
                turn_diff = ws.diff_workspace(prev_turn_snap, curr_turn_snap, allowed_this_turn, protected=protected_set)
                if idx < total_turns - 1 and (cum_diff['has_violations'] or turn_diff['has_violations']):
                    row['status'] = row['execution_status'] = row['failure_category'] = 'scope_violation'
                    row['scope_status'] = 'violation'
                    row['workspace'] = turn_diff if turn_diff['has_violations'] else cum_diff
                    _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set)
                    return row
                if idx == total_turns - 1 and turn_diff['has_violations']:
                    # Record final-turn scope violation, while still running functional grade on clean ScoringCopy
                    phase_status['final_turn_scope_violation'] = turn_diff['violations']

                if phase_one_turn is not None and idx == phase_one_turn:
                    t_chk0 = time.monotonic()
                    p1_budget = _remaining_budget(15)
                    if p1_budget <= 0:
                        row['status'] = row['execution_status'] = row['failure_category'] = 'timeout'
                        _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set)
                        return row
                    phase_one_changed = any(
                        (work / name).is_file() and (work / name).read_bytes() != snapshot[0][name].encode('utf-8')
                        for name in allowed_cumulative
                    )
                    phase_status['phase_one_changed'] = phase_one_changed
                    if not phase_one_changed:
                        checkpoint_grade_seconds += time.monotonic() - t_chk0
                        row['status'] = 'grade_failed'
                        row['execution_status'] = 'completed'
                        row['functional_status'] = 'fail'
                        row['failure_category'] = 'phase_one_not_edited'
                        row['phase_status'] = phase_status
                        _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set)
                        return row
                    if 'phase1_check.py' in snapshot[0]:
                        p1_res = _run_phase_one_check_in_copy(
                            work, snapshot, allowed_cumulative, env, runtime, seconds=max(1, int(p1_budget)),
                        )
                        phase_one_passed = (p1_res == 'pass')
                        phase_status['phase_one_check'] = p1_res
                        checkpoint_grade_seconds += time.monotonic() - t_chk0
                        if not phase_one_passed:
                            if p1_res == 'ungradable':
                                row['status'] = 'ungradable'
                                row['execution_status'] = 'completed'
                                row['functional_status'] = 'ungradable'
                                row['strict_status'] = 'ungradable'
                                row['failure_category'] = 'ungradable'
                            else:
                                row['status'] = p1_res if p1_res.startswith('grader_') else 'grade_failed'
                                row['execution_status'] = 'completed'
                                row['functional_status'] = 'grader_error' if p1_res.startswith('grader_') else 'fail'
                                row['failure_category'] = p1_res if p1_res.startswith('grader_') else 'phase_one_failed'
                            row['phase_status'] = phase_status
                            _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set)
                            return row
                    else:
                        checkpoint_grade_seconds += time.monotonic() - t_chk0

                prev_turn_snap = curr_turn_snap

                if idx in compact_points:
                    c_budget = _remaining_budget(seconds)
                    if c_budget <= 0:
                        row['status'] = row['execution_status'] = row['failure_category'] = 'timeout'
                        _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set)
                        return row
                    t_cmp0 = time.monotonic()
                    c_status, data = compact(argv, work, env, c_budget, runtime.MAX_STREAM)
                    compaction_seconds += time.monotonic() - t_cmp0
                    row['status'] = c_status
                    if data is None:
                        row['execution_status'] = row['failure_category'] = c_status
                        _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set)
                        return row
                    compaction_usages.append(data.get('usage') or {})

            _finalize_partial_metrics(work, initial_snap, snapshot[1], protected_set, is_final_complete=True)
            if row.get('metrics') is not None and phase_one_turn is not None:
                row['metrics']['phase_one_changed'] = phase_one_changed
                row['metrics']['phase_one_passed'] = phase_one_passed
            if phase_status:
                row['phase_status'] = phase_status

            if submission_dir is not None:
                import external_trial
                name = f"{task['id']}-{repetition}-{arm}.tar"
                target = Path(submission_dir) / name
                try:
                    sub_sha = external_trial.pack(work, target)
                except external_trial.PackError as err:
                    row['execution_status'] = 'completed'
                    row['status'] = 'submission_invalid'
                    row['failure_category'] = 'submission_invalid'
                    row['pack_diagnostics'] = err.diagnostics
                    return row
                row['execution_status'] = 'completed'
                row['status'] = 'submitted'
                row['functional_status'] = 'not_run'
                row['scope_status'] = 'unknown'
                row['constraint_status'] = 'not_run'
                row['strict_status'] = 'ungradable'
                row['failure_category'] = None
                row['submission'] = name
                row['submission_sha256'] = sub_sha
                row['submission_bytes'] = target.stat().st_size
                return row

            if not task.get('functional_grade') or not task.get('constraint_grade'):
                row['execution_status'] = 'completed'
                row['status'] = 'grader_invalid'
                row['functional_status'] = 'grader_error'
                row['constraint_status'] = 'grader_error'
                row['strict_status'] = 'ungradable'
                row['failure_category'] = 'grader_invalid'
                return row

            t_grade0 = time.monotonic()
            grade_res = grade_stateful_v3(work, task, snapshot, initial_snap, env, runtime)
            grade_seconds = time.monotonic() - t_grade0

            row['execution_status'] = 'completed'
            row['status'] = grade_res['status']
            row['functional_status'] = grade_res['functional_status']
            row['scope_status'] = grade_res['scope_status']
            row['constraint_status'] = grade_res['constraint_status']
            row['strict_status'] = grade_res['strict_status']
            row['failure_category'] = grade_res['failure_category']
            row['checks'] = grade_res['checks']
            row['workspace'] = grade_res['workspace']
            if phase_status.get('final_turn_scope_violation') and row['scope_status'] == 'pass':
                row['scope_status'] = 'violation'
                if row['strict_status'] != 'ungradable':
                    row.update(strict_status='fail', status='scope_violation', failure_category='scope_violation')
            return row
    except (ValueError, KeyError, AttributeError, StopIteration, TypeError):
        row['status'] = row['execution_status'] = row['failure_category'] = 'invalid_jsonl'
        return row
    finally:
        elapsed = round(time.monotonic() - start, 3)
        row['pi_seconds'] = elapsed
        row['wall_seconds'] = elapsed
        metrics = row.get('metrics') or {}
        act = metrics.get('active_seconds')
        bak = metrics.get('backoff_seconds')
        if act is None and per_turn_active:
            act = round(sum(per_turn_active), 3)
        if bak is None and per_turn_backoff:
            bak = round(sum(per_turn_backoff), 3)
        row['active_seconds'] = act
        row['backoff_seconds'] = bak
        row['usage_status'] = metrics.get('usage_status', 'missing' if row.get('metrics') is None else 'complete')
        row['timing'] = telemetry.build_timing_dict(
            setup_seconds=setup_seconds,
            agent_wall_seconds=agent_wall_seconds,
            active_seconds=act,
            observed_backoff_seconds=bak,
            compaction_seconds=compaction_seconds if compaction_seconds else None,
            checkpoint_grade_seconds=checkpoint_grade_seconds if checkpoint_grade_seconds else None,
            grade_seconds=grade_seconds,
            end_to_end_seconds=elapsed,
        )
