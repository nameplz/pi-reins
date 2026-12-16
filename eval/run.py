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

import plan as plan_mod
import telemetry
import workspace as ws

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
PUBLIC_SUITES = {
    'medium-dev': ROOT / 'eval/public/medium_dev.json',
    'resume-after-edit': ROOT / 'eval/public/resume_after_edit.json',
}
STATEFUL_SUITES = ('stateful', 'resume-after-edit')
PLAN_HASH_KEYS = plan_mod.LEGACY_V2_PLAN_HASH_KEYS
SUBMISSION_RESUME_STATUSES = ('submitted', 'grader_invalid', 'grader_timeout')
VALID_RESUMABLE_STATUSES = (
    'pass', 'grade_failed', 'partial_fix', 'scope_violation', 'timeout', 'ungradable',
    *SUBMISSION_RESUME_STATUSES,
)
ALLOWED_PRIOR_STATUSES = set(VALID_RESUMABLE_STATUSES) | {
    'rate_limited', 'pi_failed', 'codex_failed', 'invalid_jsonl', 'output_limit',
    'submission_invalid', 'pack_enospc', 'session_mismatch',
    'interrupted', 'terminated', 'fixture_invalid', 'compaction_failed',
}
REQUIRED_ADMISSION_GATES = (
    'dev_isolation',
    'docker_image_isolation',
    'dev_fixtures_and_mutants',
    'contracts_and_pytest_collection',
    'fault_injection_and_plan',
    'dev_unit_tests',
    'git_diff_check',
)


def compute_plan_hash(header):
    """Compute a deterministic SHA-256 identity for an experiment plan header (v2 or v3)."""
    return plan_mod.compute_plan_hash(header)


def validate_admission_receipt(receipt_path, *, eval_dir, expected_plan=None):
    """Strictly verify an offline Dev-only admission.json receipt bound to expected_plan before OAuth (#1, #3)."""
    receipt = json.loads(Path(receipt_path).read_text(encoding='utf-8'))
    if not isinstance(receipt, dict):
        raise ValueError('admission receipt must be a JSON object')
    if receipt.get('type') != 'admission_receipt' or receipt.get('admission_schema') != 1:
        raise ValueError('admission receipt missing valid type or admission_schema=1')
    if receipt.get('admitted') is not True:
        raise ValueError('admission receipt is not admitted')
    if receipt.get('holdout_touched') is not False:
        raise ValueError('admission receipt did not prove holdout_touched=false')
    if receipt.get('live_model_calls') != 0:
        raise ValueError('admission receipt did not prove live_model_calls=0')
    gates = receipt.get('gates')
    if not isinstance(gates, dict):
        raise ValueError('admission receipt missing gates map')
    for gate_name in REQUIRED_ADMISSION_GATES:
        g = gates.get(gate_name)
        if not isinstance(g, dict) or g.get('passed') is not True:
            raise ValueError(f'mandatory admission gate {gate_name!r} did not pass')
        details = g.get('details')
        if not isinstance(details, dict) or not details:
            raise ValueError(f'mandatory admission gate {gate_name!r} missing execution details')
        if details.get('skipped') is True:
            raise ValueError(f'mandatory admission gate {gate_name!r} was skipped')
    current_runner = plan_mod.compute_runner_bundle_sha256(eval_dir, strict=True)
    if receipt.get('runner_bundle_sha256') != current_runner:
        raise ValueError('admission receipt runner_bundle_sha256 is stale or missing')
    if expected_plan is not None:
        r_plan_hash = receipt.get('plan_hash')
        if not isinstance(r_plan_hash, str) or r_plan_hash != expected_plan['plan_hash']:
            raise ValueError('admission receipt plan_hash is missing or does not match active plan')
        r_grader = receipt.get('grader_bundle_sha256')
        if not isinstance(r_grader, dict) or r_grader != expected_plan.get('grader_sha256'):
            raise ValueError('admission receipt grader_bundle_sha256 is missing or does not match active plan')
    return receipt


def load_resumable_state(resume_path, expected_header, scheduled, *, submission_dir=None,
                         recover_truncated_tail=False, quarantine_corrupt=False,
                         fail_on_corrupt_tar=True):
    """Validate an interrupted JSONL against expected_header and return (preserved_rows, remaining_slots).

    Enforces validate_header, shard executed_slots, required v3 slot_index (#6),
    raw-byte LF recovery (#13), preserves valid-tar submitted/grader_invalid/grader_timeout
    for re-grading without re-calling models, and aborts or quarantines corrupt tars cleanly.
    """
    raw_bytes = Path(resume_path).read_bytes()
    if raw_bytes and not raw_bytes.endswith(b'\n'):
        if not recover_truncated_tail:
            raise ValueError('resume file has truncated trailing line (pass --recover-truncated-tail to recover)')
        last_nl = raw_bytes.rfind(b'\n')
        raw_bytes = raw_bytes[:last_nl + 1] if last_nl >= 0 else b''
    raw_text = raw_bytes.decode('utf-8')
    raw_lines = [line for line in raw_text.splitlines() if line.strip()]
    if not raw_lines:
        raise ValueError('resume file is empty')
    prior_header = json.loads(raw_lines[0])
    if prior_header.get('type') != 'experiment':
        raise ValueError('resume file missing experiment header')
    is_v3 = expected_header.get('plan_schema') == plan_mod.PLAN_SCHEMA
    if is_v3:
        plan_mod.validate_header(prior_header, expected_header)
        shard_slots = set(prior_header['executed_slots']) if prior_header.get('executed_slots') is not None else None
    else:
        expected_hash = compute_plan_hash(expected_header)
        recalculated_prior = compute_plan_hash(prior_header)
        stored_prior = prior_header.get('plan_hash')
        if stored_prior is not None and stored_prior != recalculated_prior:
            raise ValueError('resume header plan_hash does not match recalculated canonical hash')
        if recalculated_prior != expected_hash:
            raise ValueError('resume plan_hash mismatch; refusing to mix incompatible runs')
        shard_slots = None

    scheduled_keys = {(task['id'], arm, repetition) for task, arm, repetition in scheduled}
    valid_by_slot = {}
    seen_slots = set()
    for line_no, line in enumerate(raw_lines[1:], start=2):
        try:
            row = json.loads(line)
        except json.JSONDecodeError as err:
            raise ValueError(f'malformed JSON in resume file line {line_no}: {err}') from err
        if is_v3:
            _, slot = plan_mod.validate_slot(row, expected_header, executed_slots=shard_slots, require_slot_index=True)
            if slot not in scheduled_keys:
                raise ValueError(f'slot {slot!r} not in active scheduled subset')
        else:
            rep_val = row.get('repetition')
            if type(rep_val) is not int:
                raise ValueError(f'invalid repetition type in resume file line {line_no}: {rep_val!r}')
            slot = (row.get('task'), row.get('arm'), rep_val)
            if slot not in scheduled_keys:
                raise ValueError(f'out-of-plan slot in resume file: {slot!r}')
        if slot in seen_slots:
            raise ValueError(f'duplicate slot in resume file: {slot!r}')
        seen_slots.add(slot)
        status = row.get('status')
        if status not in ALLOWED_PRIOR_STATUSES:
            raise ValueError(f'unknown status {status!r} in resume file line {line_no}')
        if status not in VALID_RESUMABLE_STATUSES:
            continue
        if status in SUBMISSION_RESUME_STATUSES and submission_dir is not None:
            sub_dir = Path(submission_dir)
            if sub_dir.is_symlink() or not sub_dir.is_dir():
                raise ValueError(f'submission_dir is invalid or a symlink: {sub_dir}')
            try:
                plan_mod.validate_submission_file(row, sub_dir)
            except ValueError as err:
                if quarantine_corrupt:
                    sub_name = row.get('submission')
                    if isinstance(sub_name, str) and '/' not in sub_name and '..' not in sub_name:
                        bad_path = sub_dir / sub_name
                        if bad_path.is_file() and not bad_path.is_symlink():
                            q_dir = sub_dir / '.quarantine'
                            q_dir.mkdir(exist_ok=True)
                            bad_path.replace(q_dir / f'{sub_name}.corrupt.{os.getpid()}')
                    continue
                if fail_on_corrupt_tar:
                    raise ValueError(f'corrupt or missing submission tar for {slot!r} (pass --quarantine-corrupt to quarantine): {err}') from err
                continue
        elif status in ('grader_invalid', 'grader_timeout'):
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


def reconcile_resume_with_ledger(
    preserved_rows, to_run, slot_index_map, prior_attempts_by_slot, *, submission_dir=None,
):
    """Restore durable result rows and check tar ownership before scheduling model calls."""
    preserved = list(preserved_rows)
    remaining = []
    for task, arm, repetition in to_run:
        slot = (task['id'], arm, repetition)
        s_idx = slot_index_map[slot]
        attempts = sorted(prior_attempts_by_slot.get(s_idx, []), key=lambda rec: rec['attempt'])
        latest = attempts[-1] if attempts else None
        if latest and latest['status'] in VALID_RESUMABLE_STATUSES:
            snapshot = latest.get('result_row')
            if not isinstance(snapshot, dict):
                raise ValueError(f'unrecoverable prior terminal attempt for slot {s_idx}: missing result_row')
            for field in ('slot_index', 'task', 'arm', 'repetition', 'status'):
                if type(snapshot.get(field)) is not type(latest[field]) or snapshot[field] != latest[field]:
                    raise ValueError(f'ledger result_row {field} mismatch for slot {s_idx}')
            if latest['status'] in SUBMISSION_RESUME_STATUSES or snapshot.get('submission') is not None:
                if submission_dir is None:
                    raise ValueError(f'missing submission directory for prior ledger attempt in slot {s_idx}')
                for field in ('submission', 'submission_sha256'):
                    if snapshot.get(field) != latest.get(field):
                        raise ValueError(f'ledger result_row {field} mismatch for slot {s_idx}')
                plan_mod.validate_submission_file(snapshot, submission_dir)
            preserved.append({**snapshot, **telemetry.summarize_attempts(attempts)})
            continue

        if submission_dir is not None:
            tar = submission_dir / plan_mod.expected_submission_filename(task['id'], repetition, arm)
            if tar.exists() or tar.is_symlink():
                raise ValueError(f'unowned existing submission tar {tar} for slot {s_idx}')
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


def command_capture(argv, cwd, env, seconds, *, stdin=None, merge_stderr=False):
    """Capture bounded stdout into CommandResult, preserving all complete LF lines on timeout/overflow."""
    return telemetry.run_command_capture(
        argv, cwd, env, seconds, stdin=stdin, merge_stderr=merge_stderr, max_stream=MAX_STREAM,
    )


def command_timed(argv, cwd, env, seconds, *, stdin=None, merge_stderr=False):
    """Capture bounded stdout and monotonic arrival timestamps per newline-delimited JSONL record."""
    return command_capture(argv, cwd, env, seconds, stdin=stdin, merge_stderr=merge_stderr).as_legacy_timed_tuple()


def command(argv, cwd, env, seconds, *, stdin=None, merge_stderr=False):
    """Capture only bounded stdout; kill the process group on timeout/overflow/interrupt."""
    outcome, code, output, _ = command_timed(argv, cwd, env, seconds, stdin=stdin, merge_stderr=merge_stderr)
    return outcome, code, output


def events(raw, *, allow_partial=False):
    if not raw:
        return
    if not raw.endswith(b'\n'):
        if not allow_partial:
            raise ValueError('truncated JSONL')
        last_nl = raw.rfind(b'\n')
        raw = raw[:last_nl + 1] if last_nl >= 0 else b''
    for line in raw.split(b'\n')[:-1]:
        if not line.strip():
            continue
        record = json.loads(line)
        if not isinstance(record, dict) or not isinstance(record.get('type'), str):
            raise ValueError('invalid event')
        yield record


def summarize(raw, *, line_timestamps=None, allow_partial=False):
    import codex_adapter
    records = list(events(raw, allow_partial=allow_partial))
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
    observed_msgs = []
    unmetered_retries = 0
    invalid_usage = False
    for index, (event_index, message) in enumerate(assistant):
        reported = message.get('usage') or {}
        next_index = assistant[index + 1][0] if index + 1 < len(assistant) else event_index
        if (message.get('stopReason') == 'error' and all(reported.get(k) in (None, 0) for k in TOKEN_FIELDS)
                and any(e['type'] == 'auto_retry_start' for e in records[event_index + 1:next_index])):
            unmetered_retries += 1
            continue
        msg_bad = False
        for k in TOKEN_FIELDS:
            v = reported.get(k)
            if v is not None and not telemetry.is_nonneg_int(v):
                invalid_usage = True
                msg_bad = True
        # Check component sum consistency when all core fields + totalTokens are present (#16)
        inp_v, out_v, cr_v, cw_v, tot_v = (reported.get(k) for k in TOKEN_FIELDS)
        if not msg_bad and telemetry.is_nonneg_int(tot_v):
            if telemetry.is_nonneg_int(inp_v) and telemetry.is_nonneg_int(out_v):
                expected_tot = inp_v + out_v + (cr_v if telemetry.is_nonneg_int(cr_v) else 0) + (cw_v if telemetry.is_nonneg_int(cw_v) else 0)
                if tot_v != expected_tot:
                    invalid_usage = True
                    msg_bad = True
        if not msg_bad:
            observed_msgs.append(reported)
        usage.append(reported)

    session_events = [e for e in records if e.get('type') == 'session']
    session_ids = [e.get('id') for e in session_events]
    non_null_ids = [sid for sid in session_ids if sid]
    if not session_events:
        unique_session = False
    elif len(session_events) == 1:
        unique_session = True
    else:
        unique_session = len(non_null_ids) == len(session_events) and len(set(non_null_ids)) == 1
    complete = (bool(records) and records[0]['type'] == 'session' and unique_session and bool(messages)
                and settled.get('aborted') is False and messages[-1].get('stopReason') == 'stop')
    # Complete usage requires non-empty usage with input, output, cacheRead, and consistent totalTokens > 0 on every message (#16)
    measured = (not invalid_usage) and bool(usage) and all(
        telemetry.is_nonneg_int(u.get('totalTokens')) and u['totalTokens'] > 0
        and telemetry.is_nonneg_int(u.get('input')) and telemetry.is_nonneg_int(u.get('output'))
        and telemetry.is_nonneg_int(u.get('cacheRead'))
        for u in usage
    )
    tokens = {}
    for key in TOKEN_FIELDS:
        values = [u.get(key) for u in usage]
        tokens[key] = sum(values) if measured and all(telemetry.is_nonneg_int(v) for v in values) else None

    observed_tokens = telemetry.merge_observed_lower_bound(observed_msgs) if not invalid_usage else {k: None for k in TOKEN_FIELDS}

    if invalid_usage:
        usage_status = 'invalid'
    elif not usage or (tokens['totalTokens'] is None and observed_tokens.get('totalTokens') is None):
        usage_status = 'missing'
    elif not measured or not complete or unmetered_retries > 0:
        usage_status = 'partial'
    else:
        usage_status = 'complete'

    cache_hit_ratio = telemetry.compute_cache_hit_ratio(tokens)
    tool_summary = telemetry.summarize_tools_pi(records, visible_pass=VISIBLE_PASS)
    active_seconds, backoff_seconds = codex_adapter.timing_breakdown(records, line_timestamps, backend='pi')
    return {
        'complete': complete,
        'unique_session_ids': len(set(session_ids)),
        'provider_signal': provider_signal,
        'rate_limited': rate_limited,
        'retry_after_seconds': retry_after,
        'assistant_messages': len(messages),
        'retries': sum(e['type'] == 'auto_retry_start' for e in records),
        'compactions': sum(e['type'] == 'compaction_start' for e in records),
        'assistant_reported_tokens': tokens,
        'observed_tokens': observed_tokens,
        'usage_status': usage_status,
        'cache_write_reporting': 'reported' if tokens.get('cacheWrite') is not None else 'unavailable',
        'unmetered_turns': unmetered_retries,
        'unmetered_assistant_retries': unmetered_retries,
        'usage_components': {
            'assistant': dict(observed_tokens),
            'compaction': None,
            'reviewer': None,
        },
        'cache_hit_ratio': cache_hit_ratio,
        'active_seconds': active_seconds,
        'backoff_seconds': backoff_seconds,
        **tool_summary,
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


def pinned_fixture(task, files):
    additions = task.get('files_overlay', {})
    if set(additions) & files.keys() or not set(additions) <= set(task['editable']):
        raise ValueError('pinned fixture additions must be new editable paths')
    return {**task, 'files': {**files, **additions}}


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


def grade_v3(work, task, snapshot, before_snapshot, env):
    files, editable = snapshot
    return ws.grade_local(
        {**task, 'files': files, 'editable': sorted(editable)}, work,
        before_snapshot=before_snapshot, env=env, run_cmd=command, seconds=15,
        visible_pass_marker=VISIBLE_PASS,
    )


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
    """Legacy test helper. V3 grading uses workspace.run_python_check."""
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


def run_one(pi, agent, model, thinking, seconds, task, arm, repetition, scratch, env, *,
            codex_bin=None, codex_env=None, slot_index=None, submission_dir=None):
    import codex_adapter
    start = time.monotonic()
    setup_seconds = None
    agent_wall_seconds = None
    grade_seconds = None
    with tempfile.TemporaryDirectory(dir=scratch) as folder:
        work = Path(folder)
        t_setup0 = time.monotonic()
        snapshot = prepare(work, task)
        before_snap = ws.snapshot_workspace(work)
        setup_seconds = time.monotonic() - t_setup0

        protected = sorted(p for p in ('check.py',) if p in snapshot[0] and p not in snapshot[1])
        scope_note = ws.render_scope_policy(sorted(snapshot[1]), protected=protected)
        prompt = task['prompt'] + ' The provided visible check is `python3 check.py`.\n\n' + scope_note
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

        capture = command_capture(argv, work, run_env, seconds)
        agent_wall_seconds = capture.wall_seconds
        outcome = capture.outcome
        code = capture.exit_code
        stream = capture.raw_bytes
        timestamps = capture.line_timestamps

        metrics = None
        execution_status = outcome
        functional_status = 'not_run'
        scope_status = 'unknown'
        constraint_status = 'not_applicable'
        strict_status = 'fail'
        checks = None
        ws_diag = None
        sub_meta = {}

        if outcome == 'exited' and capture.has_truncated_tail:
            # Still summarize valid LF prefix as lower-bound observed_tokens while marking invalid_jsonl (#15)
            if stream:
                try:
                    metrics = (
                        codex_adapter.summarize_codex(stream, line_timestamps=timestamps, allow_partial=True)
                        if arm == 'codex'
                        else summarize(stream, line_timestamps=timestamps, allow_partial=True)
                    )
                    if isinstance(metrics, dict):
                        metrics.pop('thread_id', None)
                        metrics['complete'] = False
                        metrics['usage_status'] = 'partial'
                        metrics['assistant_reported_tokens'] = {k: None for k in TOKEN_FIELDS}
                except (ValueError, AttributeError, TypeError):
                    metrics = None
            outcome = execution_status = 'invalid_jsonl'
        elif stream:
            try:
                metrics = (
                    codex_adapter.summarize_codex(stream, line_timestamps=timestamps, allow_partial=(outcome != 'exited'))
                    if arm == 'codex'
                    else summarize(stream, line_timestamps=timestamps, allow_partial=(outcome != 'exited'))
                )
                if isinstance(metrics, dict):
                    metrics.pop('thread_id', None)
            except (ValueError, AttributeError, TypeError):
                if outcome == 'exited':
                    outcome = execution_status = 'invalid_jsonl'

        if outcome == 'exited':
            if metrics is None:
                outcome = execution_status = 'invalid_jsonl'
            elif metrics.get('rate_limited'):
                outcome = execution_status = 'rate_limited'
            elif code == 0 and metrics['complete']:
                execution_status = 'completed'
                if submission_dir is not None:
                    import external_trial
                    name = f"{task['id']}-{repetition}-{arm}.tar"
                    target = Path(submission_dir) / name
                    try:
                        sub_sha = external_trial.pack(work, target)
                        outcome = 'submitted'
                        functional_status = 'not_run'
                        scope_status = 'unknown'
                        constraint_status = 'not_applicable'
                        strict_status = 'ungradable'
                        sub_meta = {
                            'submission': name,
                            'submission_sha256': sub_sha,
                            'submission_bytes': target.stat().st_size,
                        }
                    except external_trial.PackError as err:
                        outcome = 'submission_invalid'
                        functional_status = 'not_run'
                        strict_status = 'ungradable'
                        sub_meta = {'pack_diagnostics': err.diagnostics}
                elif not task.get('grade'):
                    outcome = 'grader_invalid'
                    functional_status = 'grader_error'
                    scope_status = 'unknown'
                    constraint_status = 'not_applicable'
                    strict_status = 'ungradable'
                else:
                    t_grade0 = time.monotonic()
                    res = grade_v3(work, task, snapshot, before_snap, env)
                    grade_seconds = time.monotonic() - t_grade0
                    outcome = res['status']
                    functional_status = res['functional_status']
                    scope_status = res['scope_status']
                    constraint_status = res['constraint_status']
                    strict_status = res['strict_status']
                    checks = res['checks']
                    ws_diag = res['workspace']
            else:
                outcome = execution_status = 'codex_failed' if arm == 'codex' else 'pi_failed'

        elapsed = round(time.monotonic() - start, 3)
        active_s = metrics.get('active_seconds') if metrics else None
        backoff_s = metrics.get('backoff_seconds') if metrics else None
        row = {
            'slot_index': slot_index,
            'task': task['id'],
            'arm': arm,
            'repetition': repetition,
            'status': outcome,
            'execution_status': execution_status,
            'functional_status': functional_status,
            'scope_status': scope_status,
            'constraint_status': constraint_status,
            'strict_status': strict_status,
            'pi_seconds': elapsed,
            'wall_seconds': elapsed,
            'active_seconds': active_s,
            'backoff_seconds': backoff_s,
            'pi_exit_code': code,
            'usage_status': (metrics.get('usage_status') if metrics else 'missing'),
            'capture': capture.capture_summary(),
            'timing': telemetry.build_timing_dict(
                setup_seconds=setup_seconds,
                agent_wall_seconds=agent_wall_seconds,
                active_seconds=active_s,
                observed_backoff_seconds=backoff_s,
                grade_seconds=grade_seconds,
                end_to_end_seconds=elapsed,
            ),
            'metrics': metrics,
            **sub_meta,
        }
        if checks is not None:
            row['checks'] = checks
        if outcome.startswith('grader_'):
            row['failure_category'] = outcome
        if ws_diag is not None:
            row['workspace'] = ws_diag
        return row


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
        before_snap = ws.snapshot_workspace(work)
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
        if metrics is not None:
            metrics['phase_one_changed'] = phase_one_changed
            metrics['phase_seconds'] = durations
            metrics['resumed_same_session'] = len(streams) == 2 and outcome != 'session_mismatch'
        row = {'task': task['id'], 'arm': 'stock', 'repetition': repetition, 'status': outcome,
               'pi_exit_code': code, 'metrics': metrics}
        if len(streams) == 2 and outcome == 'exited':
            row.update(grade_v3(work, task, snapshot, before_snap, env))
        return {**row, 'pi_seconds': round(time.monotonic() - start, 3)}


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
    import codex_adapter
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pi', default='pi', help='Pi 1.9.1 executable (not a custom wrapper)')
    parser.add_argument('--codex', default='codex', help='Codex CLI 0.174.0 executable for --candidate codex')
    parser.add_argument('--agent-dir', type=Path, help='disposable Pi agent profile directory (required unless --plan-only)')
    parser.add_argument('--codex-home', type=Path, help='disposable CODEX_HOME directory for --candidate codex')
    parser.add_argument('--model', default=None, help='exact openai/<id> or openai-codex/<id> (restored from --plan if omitted)')
    parser.add_argument('--thinking', choices=['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'], default=None)
    parser.add_argument('--suite', choices=SUITES, default=None)
    parser.add_argument('--grade-mode', choices=('inline', 'separate', 'external_local'), default=None,
                        help='grading mode (restored from --plan; defaults to separate for external, external_local for public local suites)')
    parser.add_argument('--stock-only', action='store_true', default=None, help='observe stock behavior; no candidate runs')
    parser.add_argument('--no-force-compact', action='store_true', default=None,
                        help='disable forced RPC compaction in stateful/resume-after-edit suites for fair Pi vs Codex comparison')
    parser.add_argument('--retry-rate-limit', type=int, default=None,
                        help='max outside-trial retries when a trial hits 429/usage limit (rate_limited)')
    parser.add_argument('--rate-limit-wait', type=int, default=None,
                        help='minimum seconds to wait before retrying a rate_limited trial')
    parser.add_argument('--compaction-baseline', type=Path, help='completed stock-only metrics required before comparing the hint')
    parser.add_argument('--project-root', type=Path, default=ROOT, help='Git repository containing the pinned release')
    parser.add_argument('--upstream-root', type=Path, help='directory of exact public archives for the upstream suite')
    parser.add_argument('--swebench-root', type=Path, help='directory of pinned repo archives for the swebench suite')
    parser.add_argument('--tbench-root', type=Path, help='directory of Terminal-Bench task folders for the tbench suite')
    parser.add_argument('--manifest', type=Path, help='optional custom manifest JSON for swebench, tbench, or stateful')
    parser.add_argument('--submission-dir', type=Path, help='empty directory for external task snapshots (graded separately)')
    parser.add_argument('--candidate', choices=['template', 'compaction_hint', 'behavior_probe', 'diff_reviewer', 'contract_check', 'codex'], default=None,
                        help='candidate arm when not using --stock-only')
    parser.add_argument('--external-evidence', type=Path, help='matched independent stock failures for a gated external dev comparison')
    parser.add_argument('--split', choices=['dev', 'holdout'], default=None)
    parser.add_argument('--repeats', type=int, choices=range(1, 6), default=None)
    parser.add_argument('--seconds', type=int, default=None, help='per-invocation timeout in seconds')
    parser.add_argument('--trial-seconds', type=int, default=None, help='optional total per-trial timeout budget in seconds')
    parser.add_argument('--output', type=Path, help='new JSONL results file (required unless --plan-only)')
    parser.add_argument('--attempts-output', type=Path, default=None, help='JSONL attempt ledger path (defaults to <output>.attempts.jsonl)')
    parser.add_argument('--resume-attempts', type=Path, default=None, help='prior attempts.jsonl to continue attempt numbering & retry caps')
    parser.add_argument('--plan-only', action='store_true', help='generate canonical v3 plan JSON with zero auth/model calls and exit')
    parser.add_argument('--plan-out', type=Path, default=None, help='output path for --plan-only canonical plan JSON')
    parser.add_argument('--plan', type=Path, default=None, help='existing canonical plan.json to execute (restores settings if omitted)')
    parser.add_argument('--slot-index', type=str, default=None, help='slot index or list/range (e.g. "3" or "0,2-4") to run from --plan')
    parser.add_argument('--resume', type=Path, help='interrupted JSONL with matching plan_hash to preserve completed slots and continue')
    parser.add_argument('--recover-truncated-tail', action='store_true',
                        help='allow --resume to drop an incomplete final non-LF line')
    parser.add_argument('--quarantine-corrupt', action='store_true',
                        help='move corrupt submission tarballs into .quarantine/ before re-running on --resume')
    parser.add_argument('--admission', type=Path, default=None,
                        help='offline Dev-only admission.json receipt (required for live execution)')
    parser.add_argument('--https-proxy', help='optional isolation-provided HTTP CONNECT proxy URL, without credentials')
    parser.add_argument('--confirm-isolated-and-authorized', action='store_true')
    args = parser.parse_args()

    # Restore settings from --plan when omitted on CLI; reject explicit conflicts (#29)
    loaded_plan = None
    if args.plan is not None:
        try:
            loaded_plan = plan_mod.load_plan(args.plan)
        except (OSError, ValueError, TypeError) as err:
            parser.error(f'invalid --plan: {err}')
        plan_arms = loaded_plan['arms']
        plan_stock_only = (plan_arms == ['stock'])
        plan_candidate = 'template' if plan_stock_only else plan_arms[1]
        plan_no_compact = (loaded_plan.get('force_compact') is False)
        rp = loaded_plan.get('retry_policy') or {}
        defaults_from_plan = {
            'model': loaded_plan['model'],
            'thinking': loaded_plan['thinking'],
            'suite': loaded_plan['suite'],
            'split': loaded_plan['split'],
            'grade_mode': loaded_plan['grade_mode'],
            'repeats': loaded_plan['repeats'],
            'seconds': loaded_plan['seconds_per_invocation'],
            'trial_seconds': loaded_plan.get('trial_seconds'),
            'stock_only': plan_stock_only,
            'candidate': plan_candidate,
            'no_force_compact': plan_no_compact,
            'retry_rate_limit': rp.get('retry_rate_limit', 0),
            'rate_limit_wait': rp.get('rate_limit_wait', 60),
        }
        for key, pval in defaults_from_plan.items():
            cur = getattr(args, key)
            if cur is None:
                setattr(args, key, pval)
            elif cur != pval:
                parser.error(f'--{key.replace("_", "-")} ({cur!r}) conflicts with --plan ({pval!r})')
    else:
        if args.model is None or args.thinking is None:
            parser.error('--model and --thinking are required unless --plan is supplied')
        if args.suite is None:
            args.suite = 'smoke'
        if args.split is None:
            args.split = 'dev'
        if args.repeats is None:
            args.repeats = 2
        if args.seconds is None:
            args.seconds = 120
        if args.stock_only is None:
            args.stock_only = False
        if args.no_force_compact is None:
            args.no_force_compact = False
        if args.candidate is None:
            args.candidate = 'template'
        if args.retry_rate_limit is None:
            args.retry_rate_limit = 0
        if args.rate_limit_wait is None:
            args.rate_limit_wait = 60

    if args.plan_only:
        if args.plan_out is None:
            parser.error('--plan-out is required with --plan-only')
    else:
        if not args.confirm_isolated_and_authorized:
            parser.error('run only in an isolated environment with explicit permission to use the subscription')
        if args.admission is None:
            parser.error('--admission <admission.json> is required for live execution')
        if args.agent_dir is None:
            parser.error('--agent-dir is required unless --plan-only is set')
        if args.output is None:
            parser.error('--output is required unless --plan-only is set')

    if args.slot_index is not None and args.plan is None:
        parser.error('--slot-index requires --plan <plan.json>')

    if args.suite in (*PINNED_PROJECT_SUITES, 'upstream') and not args.stock_only:
        parser.error('the real repository suites are for stock-only observation before selecting a candidate')
    if args.suite == 'upstream' and not args.upstream_root:
        parser.error('--upstream-root is required for the upstream suite')
    external = args.suite in ('swebench', 'tbench')
    codex_mode = not args.stock_only and args.candidate == 'codex'
    if args.grade_mode is None:
        if external:
            args.grade_mode = 'separate'
        elif args.suite in PUBLIC_SUITES and args.manifest is None:
            args.grade_mode = 'external_local'
        else:
            args.grade_mode = 'inline'
    external_local = (args.grade_mode == 'external_local')
    requires_submission_dir = (external or external_local)
    if args.suite == 'compaction' and not args.stock_only and args.candidate != 'compaction_hint':
        parser.error('compaction suite requires --stock-only or --candidate compaction_hint')
    if not args.stock_only and args.candidate == 'compaction_hint' and args.suite not in ('compaction', *STATEFUL_SUITES):
        parser.error('--candidate compaction_hint is only supported on compaction and stateful suites')
    if codex_mode:
        try:
            codex_adapter.validate_codex_effort(args.thinking)
        except ValueError as err:
            parser.error(str(err))
        if args.suite in STATEFUL_SUITES and not args.no_force_compact:
            parser.error('--no-force-compact is required when comparing --candidate codex on stateful/resume-after-edit suites')
    if external and not codex_mode and (args.split != 'dev' or (args.stock_only and args.repeats != 1)
                     or (not args.stock_only and (args.suite != 'swebench' or args.candidate not in ('behavior_probe', 'diff_reviewer', 'contract_check')
                                                  or args.repeats != 2 or args.external_evidence is None))):
        parser.error('external runs require stock dev calibration or a gated two-repeat SWE-bench dev pair')
    if external and codex_mode and args.split != 'dev':
        parser.error('head-to-head external Codex comparisons run on dev split first')
    if not external and args.candidate in ('behavior_probe', 'diff_reviewer', 'contract_check'):
        parser.error('this candidate is gated to the external dev experiment')
    if codex_mode and not args.plan_only and args.codex_home is None:
        parser.error('--codex-home is required for --candidate codex')
    if args.retry_rate_limit < 0 or args.rate_limit_wait < 0:
        parser.error('--retry-rate-limit and --rate-limit-wait must be non-negative')
    if requires_submission_dir and not args.plan_only and (args.submission_dir is None or not args.submission_dir.is_dir()
                     or args.submission_dir.is_symlink() or (not args.resume and args.slot_index is None and any(args.submission_dir.iterdir()))):
        parser.error('provide an empty --submission-dir for external/external_local tasks (or pass --resume/--slot-index); grade outside the OAuth runner')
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
    if args.trial_seconds is not None and args.trial_seconds < args.seconds:
        parser.error('--trial-seconds must be >= --seconds')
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

    # Resolve canonical public manifest so host and runner image compute identical fixtures_sha256 & plan_hash (#4, #5)
    if args.manifest is not None:
        manifest_path = args.manifest
    elif args.suite in PUBLIC_SUITES and PUBLIC_SUITES[args.suite].is_file():
        manifest_path = PUBLIC_SUITES[args.suite]
    else:
        manifest_path = SUITES[args.suite]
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
        stateful_trial.validate_stateful_tasks(all_tasks, allow_public_only=(manifest_path == PUBLIC_SUITES.get(args.suite)))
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
        try:
            tasks = [pinned_fixture(task, files) for task in tasks]
        except ValueError as err:
            parser.error(str(err))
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
        if not args.stock_only and not args.plan_only:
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

    candidate_sha = (
        hashlib.sha256((ROOT / 'eval/candidates/compaction-hint.ts').read_bytes()).hexdigest()
        if candidate == 'compaction_hint' and not args.stock_only and args.suite in ('compaction', *STATEFUL_SUITES)
        else None
    )
    if external and not args.stock_only:
        if candidate == 'behavior_probe':
            candidate_sha = hashlib.sha256(external_trial.BEHAVIOR_PROBE.read_bytes()).hexdigest()
        elif candidate == 'diff_reviewer':
            candidate_sha = external_trial.sha256(external_trial.DIFF_REVIEWER)
        elif candidate == 'contract_check':
            candidate_sha = {path.name: external_trial.sha256(path)
                             for path in (external_trial.CONTRACT_CHECK, external_trial.DIFF_REVIEWER)}

    private_manifest_sha = None
    if loaded_plan is not None:
        private_manifest_sha = loaded_plan.get('private_manifest_sha256')
    elif args.suite in PUBLIC_SUITES and SUITES[args.suite].is_file():
        private_manifest_sha = plan_mod.sha256_file(SUITES[args.suite])

    planned_codex_version = codex_adapter.CODEX_VERSION_FULL if codex_mode else None
    canonical_plan = plan_mod.build_plan(
        pi_version=VERSION,
        codex_version=planned_codex_version,
        model=args.model,
        thinking=args.thinking,
        suite=args.suite,
        split=args.split,
        repeats=args.repeats,
        seconds_per_invocation=args.seconds,
        trial_seconds=args.trial_seconds,
        retry_rate_limit=args.retry_rate_limit,
        rate_limit_wait=args.rate_limit_wait,
        arms=['stock'] if args.stock_only else ['stock', candidate],
        force_compact=(not args.no_force_compact) if args.suite in STATEFUL_SUITES else None,
        tasks=tasks,
        fixtures_sha256=hashlib.sha256(fixture_bytes).hexdigest(),
        private_manifest_sha256=private_manifest_sha,
        template_sha256=hashlib.sha256(TEMPLATE.read_bytes()).hexdigest(),
        candidate_sha256=candidate_sha,
        scope_policy_sha256=ws.scope_policy_sha256(),
        eval_dir=ROOT / 'eval',
        grade_mode=args.grade_mode,
        grader_sha256=(loaded_plan['grader_sha256'] if loaded_plan is not None else None),
        environment=(loaded_plan['environment'] if loaded_plan is not None else None),
        stock_only=args.stock_only,
        candidate=candidate,
    )

    if args.plan_only:
        if args.admission is not None:
            try:
                validate_admission_receipt(args.admission, eval_dir=ROOT / 'eval', expected_plan=canonical_plan)
            except (OSError, ValueError, TypeError) as err:
                parser.error(f'invalid --admission receipt: {err}')
        plan_mod.write_plan(canonical_plan, args.plan_out)
        print(json.dumps({'plan_hash': canonical_plan['plan_hash'], 'planned_runs': canonical_plan['planned_runs']}))
        return 0

    if loaded_plan is not None:
        try:
            plan_mod.verify_role_bundle(loaded_plan, ROOT / 'eval', role='runner')
            if loaded_plan['plan_hash'] != canonical_plan['plan_hash']:
                raise ValueError(f'CLI arguments or fixtures do not match --plan hash ({loaded_plan["plan_hash"]})')
            canonical_plan = loaded_plan
        except (OSError, ValueError, TypeError) as err:
            parser.error(f'invalid --plan: {err}')

    # Verify offline admission receipt bound to canonical_plan BEFORE any OAuth or provider check (#1, #3)
    if args.admission is not None:
        try:
            validate_admission_receipt(args.admission, eval_dir=ROOT / 'eval', expected_plan=canonical_plan)
        except (OSError, ValueError, TypeError) as err:
            parser.error(f'invalid --admission receipt: {err}')

    # Only overlay private grading scripts in explicit inline mode on host; never in external_local (#4)
    if args.grade_mode == 'inline' and args.suite in PUBLIC_SUITES and manifest_path == PUBLIC_SUITES[args.suite] and SUITES[args.suite].is_file():
        priv_by_id = {t['id']: t for t in json.loads(SUITES[args.suite].read_text(encoding='utf-8'))}
        for t in tasks:
            priv = priv_by_id.get(t['id']) or {}
            for gk in ('grade', 'functional_grade', 'constraint_grade'):
                if gk in priv and gk not in t:
                    t[gk] = priv[gk]
    if args.grade_mode == 'inline' and args.suite in ('medium-dev', 'maintenance', 'resume-after-edit', 'stateful'):
        for task in tasks:
            if args.suite in STATEFUL_SUITES:
                if not task.get('functional_grade') or not task.get('constraint_grade'):
                    parser.error(f'inline mode requires private functional_grade/constraint_grade on task {task["id"]!r} (use --grade-mode external_local for public runner)')
            elif not task.get('grade'):
                parser.error(f'inline mode requires private grade on task {task["id"]!r} (use --grade-mode external_local for public runner)')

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

    tasks_by_id = {t['id']: t for t in tasks}
    scheduled_slots = canonical_plan['schedule']
    if args.slot_index is not None:
        try:
            selected_indices = set(plan_mod.parse_slot_indices(args.slot_index, len(scheduled_slots)))
        except ValueError as err:
            parser.error(str(err))
        active_slots = [s for s in scheduled_slots if s['slot_index'] in selected_indices]
    else:
        selected_indices = None
        active_slots = list(scheduled_slots)

    scheduled = [(tasks_by_id[s['task']], s['arm'], s['repetition']) for s in active_slots]
    slot_index_map = {(s['task'], s['arm'], s['repetition']): s['slot_index'] for s in scheduled_slots}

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
            if codex_version != codex_adapter.CODEX_VERSION_FULL:
                parser.error(f'expected Codex {codex_adapter.CODEX_VERSION_FULL}, got {codex_version!r}')
            c_auth = command([codex_bin, 'login', 'status'], scratch, codex_env, 15, merge_stderr=True)
            auth_text = c_auth[2].decode(errors='replace').lower() if c_auth[:2] == ('exited', 0) else ''
            import re as _re
            valid_codex_oauth = (
                c_auth[:2] == ('exited', 0)
                and 'not logged in' not in auth_text
                and bool(_re.search(r'\blogged in\b.*\b(chatgpt|oauth|subscription)\b', auth_text))
            )
            if not valid_codex_oauth:
                parser.error('Codex CLI is not logged in with ChatGPT OAuth subscription inside --codex-home')

        header = dict(canonical_plan)
        header.update({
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
            'grade_mode': canonical_plan['grade_mode'],
            'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        })
        if selected_indices is not None:
            header['executed_slots'] = sorted(selected_indices)

        preserved_rows = []
        to_run = scheduled
        if args.resume:
            try:
                preserved_rows, to_run = load_resumable_state(
                    args.resume, header, scheduled,
                    submission_dir=args.submission_dir if requires_submission_dir else None,
                    recover_truncated_tail=args.recover_truncated_tail,
                    quarantine_corrupt=args.quarantine_corrupt,
                )
            except (OSError, ValueError, KeyError, TypeError) as err:
                parser.error(f'cannot resume from {args.resume}: {err}')

        attempts_path = args.attempts_output or args.output.with_suffix(args.output.suffix + '.attempts.jsonl')
        ledger = telemetry.AttemptLedger(attempts_path, plan_hash=header['plan_hash'])
        prior_attempts_by_slot = {}
        if args.resume_attempts is not None:
            try:
                prior_attempts_by_slot = ledger.load_prior(args.resume_attempts, header['plan_hash'], plan_obj=header)
            except (OSError, ValueError, TypeError) as err:
                parser.error(f'cannot load --resume-attempts {args.resume_attempts}: {err}')

        try:
            preserved_rows, to_run = reconcile_resume_with_ledger(
                preserved_rows, to_run, slot_index_map, prior_attempts_by_slot,
                submission_dir=args.submission_dir if requires_submission_dir else None,
            )
        except (OSError, ValueError, KeyError, TypeError) as err:
            parser.error(f'cannot reconcile resume/ledger state: {err}')

        with args.output.open('x', encoding='utf-8') as report:
            if args.resume_attempts is not None:
                ledger.copy_prior_to_output(args.resume_attempts)

            def emit(row):
                print(json.dumps(row, allow_nan=False), file=report, flush=True)
            emit(header)
            for row in preserved_rows:
                emit(row)

            def execute_trial(task, arm, repetition, s_idx):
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
                        codex_bin=codex_bin, codex_env=codex_env, slot_index=s_idx)
                if args.suite in STATEFUL_SUITES:
                    return stateful_trial.run_stateful_trial(
                        pi, agent, args.model, args.thinking, args.seconds, task, arm,
                        repetition, scratch, env, sys.modules[__name__], track=args.suite,
                        force_compact=not args.no_force_compact, codex_bin=codex_bin, codex_env=codex_env,
                        slot_index=s_idx, trial_seconds=args.trial_seconds,
                        submission_dir=args.submission_dir if external_local else None)
                return run_one(pi, agent, args.model, args.thinking, args.seconds, task, arm, repetition,
                               scratch, env, codex_bin=codex_bin, codex_env=codex_env, slot_index=s_idx,
                               submission_dir=args.submission_dir if external_local else None)

            for task, arm, repetition in to_run:
                s_idx = slot_index_map[(task['id'], arm, repetition)]
                slot_attempts = list(prior_attempts_by_slot.get(s_idx, []))
                prior_rl_retries = sum(1 for a in slot_attempts if a.get('status') == 'rate_limited')
                attempts = prior_rl_retries
                # Check retry cap BEFORE calling execute_trial (#11)
                if prior_rl_retries > args.retry_rate_limit:
                    row = {
                        'slot_index': s_idx, 'task': task['id'], 'arm': arm, 'repetition': repetition,
                        'status': 'rate_limited', 'execution_status': 'rate_limited',
                        'failure_category': 'rate_limited', 'pi_seconds': 0.0, 'wall_seconds': 0.0,
                        'metrics': None, 'rate_limit_retries': prior_rl_retries,
                        **telemetry.summarize_attempts(slot_attempts),
                    }
                    emit(row)
                    return 2
                while True:
                    attempt_num = len(slot_attempts) + 1
                    row = execute_trial(task, arm, repetition, s_idx)
                    row['slot_index'] = s_idx
                    wait_s = 0.0
                    will_retry = row['status'] == 'rate_limited' and attempts < args.retry_rate_limit
                    if will_retry:
                        wait_s = float(max(
                            args.rate_limit_wait,
                            (row.get('metrics') or {}).get('retry_after_seconds') or 0,
                        ))
                    m = row.get('metrics') or {}
                    if attempts and not will_retry:
                        row['rate_limit_retries'] = attempts
                    rec = ledger.record(
                        slot_index=s_idx,
                        task=task['id'],
                        arm=arm,
                        repetition=repetition,
                        attempt=attempt_num,
                        status=row['status'],
                        wall_seconds=row.get('wall_seconds') or row.get('pi_seconds'),
                        active_seconds=row.get('active_seconds'),
                        backoff_seconds=row.get('backoff_seconds'),
                        retry_wait_seconds=wait_s,
                        provider_signal=m.get('provider_signal'),
                        retry_after_seconds=m.get('retry_after_seconds'),
                        usage_status=row.get('usage_status') or m.get('usage_status'),
                        observed_tokens=m.get('observed_tokens'),
                        assistant_reported_tokens=m.get('assistant_reported_tokens'),
                        turns_completed=m.get('turns_completed'),
                        result_row=(None if will_retry else row),
                    )
                    slot_attempts.append(rec)
                    if will_retry:
                        attempts += 1
                        print(f'{task["id"]} rep={repetition} {arm}: rate_limited (retry {attempts}/{args.retry_rate_limit} after {wait_s}s)', flush=True)
                        time.sleep(wait_s)
                        continue
                    row.update(telemetry.summarize_attempts(slot_attempts))
                    break
                emit(row)
                print(f'{task["id"]} rep={repetition} {arm}: {row["status"]}', flush=True)
                if row['status'] not in ('pass', 'grade_failed', 'scope_violation', 'submitted', 'timeout'):
                    return 2  # Don't spend further requests after a runtime/provider failure.
    return 0


if __name__ == '__main__':
    sys.exit(main())
