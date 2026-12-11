"""Terminal-Bench 2.0 task adapter for isolated Pi Reins evaluation."""
import hashlib
from pathlib import Path, PurePosixPath
import shutil
import sys
import tempfile
import time

REQUIRED_FIELDS = ('id', 'split', 'task_dir')


def _safe_relpath(name):
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or '..' in path.parts:
        raise ValueError(f'unsafe path in tbench manifest: {name!r}')
    return path.as_posix()


def _dir_sha256(root):
    digest = hashlib.sha256()
    for path in sorted(p for p in Path(root).rglob('*') if p.is_file()):
        rel = path.relative_to(root).as_posix()
        digest.update(rel.encode('utf-8') + b'\0')
        digest.update(path.read_bytes() + b'\0')
    return digest.hexdigest()


def validate_manifest(tasks):
    if not isinstance(tasks, list):
        raise ValueError('tbench manifest must be a JSON list')
    seen = set()
    for task in tasks:
        if not isinstance(task, dict):
            raise ValueError('each tbench task must be an object')
        for field in REQUIRED_FIELDS:
            if field not in task:
                raise ValueError(f'missing required field {field!r}')
        if task['id'] in seen or not isinstance(task['id'], str) or not task['id']:
            raise ValueError(f'duplicate or invalid task id: {task.get("id")!r}')
        seen.add(task['id'])
        if task['split'] not in ('dev', 'holdout'):
            raise ValueError(f'invalid split for {task["id"]}')
        _safe_relpath(task['task_dir'])


def load_tbench_task(task, tbench_root):
    """Validate and resolve instruction, initial workspace, and hidden tests outside agent view."""
    task_path = Path(tbench_root) / _safe_relpath(task['task_dir'])
    instruction_path = task_path / 'instruction.md'
    tests_dir = task_path / 'tests'
    if not instruction_path.is_file() or instruction_path.is_symlink():
        raise ValueError(f'missing instruction.md for {task["id"]}')
    if not tests_dir.is_dir() or tests_dir.is_symlink():
        raise ValueError(f'missing hidden tests/ directory for {task["id"]}')
    instruction = instruction_path.read_text(encoding='utf-8')
    if 'instruction_sha256' in task:
        if hashlib.sha256(instruction.encode('utf-8')).hexdigest() != task['instruction_sha256']:
            raise ValueError(f'instruction SHA-256 mismatch for {task["id"]}')
    if 'tests_sha256' in task:
        if _dir_sha256(tests_dir) != task['tests_sha256']:
            raise ValueError(f'tests SHA-256 mismatch for {task["id"]}')
    workspace_src = None
    for candidate in (task_path / 'workspace', task_path / 'environment' / 'workspace'):
        if candidate.is_dir() and not candidate.is_symlink():
            workspace_src = candidate
            break
    return {
        'instruction': instruction,
        'workspace_src': workspace_src,
        'tests_dir': tests_dir,
    }


def prepare_workspace(work, workspace_src):
    """Copy initial workspace files without exposing hidden tests/."""
    if workspace_src is None:
        return
    for item in workspace_src.rglob('*'):
        rel = item.relative_to(workspace_src)
        if item.is_symlink():
            raise ValueError(f'symlinks are not permitted in workspace template: {rel}')
        dest = work / rel
        if item.is_dir():
            dest.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dest)


def grade_tbench(work, tests_dir, task, env, runtime, *, test_timeout=60):
    """Run hidden Terminal-Bench verifier against work with TEST_DIR pointing outside work."""
    with tempfile.TemporaryDirectory() as hidden_root:
        staged_tests = Path(hidden_root) / 'tests'
        shutil.copytree(tests_dir, staged_tests, symlinks=False)
        grade_env = {**env, 'TEST_DIR': str(staged_tests), 'WORK_DIR': str(work)}
        custom_cmd = task.get('test_cmd')
        if custom_cmd:
            argv = [part.replace('{TEST_DIR}', str(staged_tests)) for part in custom_cmd]
        elif (staged_tests / 'test.sh').is_file():
            argv = ['sh', str(staged_tests / 'test.sh')]
        else:
            argv = [sys.executable, '-m', 'pytest', '-q', str(staged_tests)]
        outcome, code, _ = runtime.command(argv, work, grade_env, test_timeout)
        if outcome != 'exited':
            return 'grader_' + outcome, 'grader_' + outcome
        if code == 0:
            return 'pass', None
        return 'grade_failed', 'test_failed'


def run_tbench_trial(pi, agent, model, thinking, seconds, task, arm, repetition, scratch, env, tbench_root, runtime):
    start = time.monotonic()
    loaded = load_tbench_task(task, tbench_root)
    with tempfile.TemporaryDirectory(dir=scratch) as folder:
        work = Path(folder)
        prepare_workspace(work, loaded['workspace_src'])
        prompt = loaded['instruction']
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
                    outcome, failure_category = grade_tbench(work, loaded['tests_dir'], task, env, runtime)
                else:
                    outcome = 'pi_failed'
                    failure_category = 'pi_failed'
        else:
            failure_category = outcome
        return {
            'task': task['id'], 'track': 'tbench', 'arm': arm, 'repetition': repetition,
            'status': outcome, 'failure_category': failure_category,
            'pi_seconds': elapsed, 'pi_exit_code': code, 'metrics': metrics,
        }
