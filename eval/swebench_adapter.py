"""SWE-bench (Verified / Live / Pro) adapter for isolated Pi Reins evaluation."""
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile
import tempfile
import time

REQUIRED_FIELDS = (
    'id', 'split', 'repo', 'base_commit', 'archive', 'archive_sha256',
    'problem_statement', 'test_patch', 'fail_to_pass', 'pass_to_pass',
)
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024


def _safe_relpath(name):
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or '..' in path.parts:
        raise ValueError(f'unsafe archive or manifest path: {name!r}')
    return path.as_posix()


def validate_manifest(tasks):
    if not isinstance(tasks, list):
        raise ValueError('swebench manifest must be a JSON list')
    seen = set()
    for task in tasks:
        if not isinstance(task, dict):
            raise ValueError('each task must be an object')
        for field in REQUIRED_FIELDS:
            if field not in task:
                raise ValueError(f'missing required field {field!r}')
        if task['id'] in seen or not isinstance(task['id'], str) or not task['id']:
            raise ValueError(f'duplicate or invalid task id: {task.get("id")!r}')
        seen.add(task['id'])
        if task['split'] not in ('dev', 'holdout'):
            raise ValueError(f'invalid split for {task["id"]}')
        _safe_relpath(task['archive'])
        if not isinstance(task['fail_to_pass'], list) or not task['fail_to_pass']:
            raise ValueError(f'fail_to_pass must be a non-empty list for {task["id"]}')
        if not isinstance(task['pass_to_pass'], list):
            raise ValueError(f'pass_to_pass must be a list for {task["id"]}')
        for path in task.get('immutable_paths', ()):
            _safe_relpath(path)
        for path in task.get('gold_files', ()):
            _safe_relpath(path)


def extract_repo_archive(task, archive_root, work):
    """Verify SHA-256 and extract a git-archive tarball into work, then commit a clean git baseline."""
    archive_path = Path(archive_root) / _safe_relpath(task['archive'])
    if not archive_path.is_file() or archive_path.is_symlink():
        raise ValueError(f'missing archive: {archive_path}')
    if archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError(f'archive exceeds size limit: {archive_path}')
    raw = archive_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != task['archive_sha256']:
        raise ValueError(f'archive SHA-256 mismatch for {task["id"]}')
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:*') as bundle:
        for member in bundle.getmembers():
            if member.issym() or member.islnk() or member.isdev():
                raise ValueError(f'unsupported tar entry type: {member.name}')
            if member.isdir():
                if member.name in ('.', './', ''):
                    continue
                rel = _safe_relpath(member.name.rstrip('/'))
                (work / rel).mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                continue
            rel = _safe_relpath(member.name)
            dest = work / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = bundle.extractfile(member)
            if data is None:
                raise ValueError(f'unreadable tar member: {member.name}')
            dest.write_bytes(data.read())
    git_env = {
        'PATH': os.environ.get('PATH', os.defpath),
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_AUTHOR_NAME': 'reins-eval',
        'GIT_AUTHOR_EMAIL': 'eval@localhost',
        'GIT_COMMITTER_NAME': 'reins-eval',
        'GIT_COMMITTER_EMAIL': 'eval@localhost',
    }
    subprocess.run(['git', 'init', '-q'], cwd=work, env=git_env, check=True, timeout=15)
    subprocess.run(['git', 'add', '-A'], cwd=work, env=git_env, check=True, timeout=30)
    subprocess.run(['git', 'commit', '-q', '-m', f'baseline {task["base_commit"]}'],
                   cwd=work, env=git_env, check=True, timeout=30)


def changed_files(work, env):
    """Return sorted relative POSIX paths modified, added, or deleted relative to baseline HEAD."""
    tracked = subprocess.check_output(
        ['git', 'diff', '--name-only', 'HEAD'], cwd=work, env=env, timeout=15, text=True
    ).splitlines()
    untracked = subprocess.check_output(
        ['git', 'ls-files', '--others', '--exclude-standard'], cwd=work, env=env, timeout=15, text=True
    ).splitlines()
    return sorted({line.strip() for line in (*tracked, *untracked) if line.strip()})


def _run_pytest_targets(work, targets, test_cmd, env, runtime, timeout=60):
    if not targets:
        return 'exited', 0
    argv = [*test_cmd, *targets]
    outcome, code, _ = runtime.command(argv, work, env, timeout)
    return outcome, code


def grade_swebench(work, task, env, runtime, *, test_timeout=60):
    """Apply hidden test_patch externally, run tests, and return (status, failure_category, touched)."""
    touched = changed_files(work, env)
    immutable = set(task.get('immutable_paths', ()))
    if immutable and (set(touched) & immutable):
        return 'scope_violation', 'scope_violation', touched
    test_patch = task['test_patch']
    if test_patch.strip():
        apply_proc = subprocess.run(
            ['git', 'apply', '--whitespace=nowarn', '-'],
            input=test_patch.encode('utf-8'),
            cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
        )
        if apply_proc.returncode != 0:
            return 'grader_invalid', 'patch_apply_failed', touched
    test_cmd = task.get('test_cmd') or [sys.executable, '-m', 'pytest', '-q']
    grade_env = {**env, 'PYTHONPATH': str(work) + (os.pathsep + str(work / 'src') if (work / 'src').is_dir() else '')}
    p2p_outcome, p2p_code = _run_pytest_targets(work, task['pass_to_pass'], test_cmd, grade_env, runtime, test_timeout)
    if p2p_outcome != 'exited':
        return 'grader_' + p2p_outcome, 'grader_' + p2p_outcome, touched
    if p2p_code != 0:
        return 'grade_failed', 'regression_introduced', touched
    f2p_outcome, f2p_code = _run_pytest_targets(work, task['fail_to_pass'], test_cmd, grade_env, runtime, test_timeout)
    if f2p_outcome != 'exited':
        return 'grader_' + f2p_outcome, 'grader_' + f2p_outcome, touched
    if f2p_code == 0:
        return 'pass', None, touched
    gold = set(task.get('gold_files', ()))
    if gold and set(touched).isdisjoint(gold):
        return 'grade_failed', 'localization_miss', touched
    return 'grade_failed', 'partial_fix', touched


def run_swebench_trial(pi, agent, model, thinking, seconds, task, arm, repetition, scratch, env, archive_root, runtime):
    start = time.monotonic()
    with tempfile.TemporaryDirectory(dir=scratch) as folder:
        work = Path(folder)
        extract_repo_archive(task, archive_root, work)
        prompt = task['problem_statement']
        flags = []
        if arm == 'template':
            flags = ['--prompt-template', str(runtime.TEMPLATE)]
            prompt = '/reins-verify "' + prompt.replace('\\', '\\\\').replace('"', '\\"') + '"'
        argv = [pi, '--agent-dir', str(agent), *runtime.CLEAN_FLAGS, *flags, '--mode', 'json',
                '--tools', 'read,bash,edit,write', '--model', model, '--thinking', thinking, '--', prompt]
        outcome, code, stream = runtime.command(argv, work, env, seconds)
        elapsed = round(time.monotonic() - start, 3)
        metrics = None
        failure_category = None
        if outcome == 'exited':
            try:
                metrics = runtime.summarize(stream)
            except (ValueError, AttributeError, TypeError):
                outcome = 'invalid_jsonl'
                failure_category = 'invalid_jsonl'
            else:
                if code == 0 and metrics['complete']:
                    outcome, failure_category, touched = grade_swebench(work, task, env, runtime)
                    metrics['touched_files_count'] = len(touched)
                else:
                    outcome = 'pi_failed'
                    failure_category = 'pi_failed'
        else:
            failure_category = outcome
        return {
            'task': task['id'], 'track': 'swebench', 'arm': arm, 'repetition': repetition,
            'status': outcome, 'failure_category': failure_category,
            'pi_seconds': elapsed, 'pi_exit_code': code, 'metrics': metrics,
        }
