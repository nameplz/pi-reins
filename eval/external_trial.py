"""Public-only execution for external benchmark tasks; no hidden data enters Pi's runner."""
import errno
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tarfile
import tempfile
import time

MAX_BYTES = 80 * 1024 * 1024
MAX_MEMBERS = 30000


class PackError(ValueError):
    """Structured packaging failure with stage, exception/errno, and workspace/disk counters."""
    def __init__(self, message, diagnostics):
        super().__init__(message)
        self.diagnostics = diagnostics


def _disk_counters(directory):
    try:
        usage = shutil.disk_usage(directory)
        return usage.free, usage.total
    except OSError:
        return None, None
BEHAVIOR_PROBE = Path(__file__).resolve().parent / 'candidates/behavior-probe.ts'
DIFF_REVIEWER = Path(__file__).resolve().parent / 'candidates/diff-reviewer.ts'
REVIEW_KIND = 'reins-diff-reviewer'
CONTRACT_CHECK = Path(__file__).resolve().parent / 'candidates/contract-check.ts'
CONTRACT_KIND = 'reins-contract-check'


def validate_reviewer_plan(tasks, evidence, model, thinking, seconds, *, require_pytest=True):
    if not 2 <= len(tasks) <= 3 or (require_pytest and not any(t['id'] == 'pytest-dev__pytest-10356' for t in tasks)):
        raise ValueError('pairs require two or three reproduced failures (including Pytest for the diff review)')
    for task in tasks:
        expected = (task['archive_sha256'], hashlib.sha256(task['prompt'].encode()).hexdigest(), model, thinking, seconds)
        rows = [r for r in evidence if r['task'] == task['id']]
        if len(rows) != 2 or len({r['batch_sha256'] for r in rows}) != 2:
            raise ValueError('two independent stock batches are required')
        for row in rows:
            if (tuple(row[k] for k in ('archive_sha256', 'prompt_sha256', 'model', 'thinking', 'seconds')) != expected
                    or row['arm'] != 'stock' or row['status'] != 'grade_failed' or row['failure_category'] != 'partial_fix'
                    or not all(re.fullmatch(r'[a-f0-9]{64}', row[k]) for k in ('batch_sha256', 'submission_sha256'))):
                raise ValueError('unmatched reproduced failure')


def intervention_attempts(entries, kind):
    attempts = sum(e.get('type') == 'custom' and e.get('customType') == kind for e in entries)
    if attempts > 1:
        raise ValueError('intervention exceeded its one-attempt limit')
    return attempts


def merge_review_usage(metrics, raw, token_fields):
    entries = [json.loads(line) for line in raw.split(b'\n') if line]
    attempts = intervention_attempts(entries, REVIEW_KIND)
    records = [e.get('usage') or {} for e in entries if e.get('type') == 'usage' and e.get('kind') == REVIEW_KIND]
    if attempts > 1 or len(records) > attempts:
        raise ValueError('diff reviewer exceeded its one-attempt limit')
    metrics['diff_reviewer_attempts'] = attempts
    component = {key: 0 if attempts == 0 else (records[0].get(key) if records else None) for key in token_fields}
    if attempts and (type(component['totalTokens']) is not int or component['totalTokens'] <= 0):
        component = dict.fromkeys(token_fields)
    metrics['diff_reviewer_reported_tokens'] = component
    main = metrics['assistant_reported_tokens']
    metrics['assistant_reported_tokens'] = {key: main[key] + component[key] if type(main.get(key)) is int
                                           and type(component[key]) is int and component[key] >= 0 else None for key in token_fields}


def validate_pair_plan(tasks, evidence, model, thinking, seconds):
    if len(tasks) != 1:
        raise ValueError('compare on exactly one repeated failure')
    task = tasks[0]
    expected = (task['id'], task['archive_sha256'], hashlib.sha256(task['prompt'].encode()).hexdigest(),
                model, thinking, seconds)
    matching = set()
    for row in evidence:
        if (tuple(row[k] for k in ('task', 'archive_sha256', 'prompt_sha256', 'model', 'thinking', 'seconds'))
                != expected or row['arm'] != 'stock' or row['status'] != 'grade_failed'
                or row['failure_category'] != 'partial_fix' or row['oracle'] != 'public_precedence'):
            raise ValueError('mismatched stock evidence')
        digest = row['submission_sha256']
        if not re.fullmatch(r'[a-f0-9]{64}', digest):
            raise ValueError('invalid evidence snapshot digest')
        matching.add(row['batch_sha256'])
    if len(matching) < 2:
        raise ValueError('independent stock batches required')


def archive_name(name):
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or '..' in path.parts or path.as_posix() != name:
        raise ValueError('unsafe archive path')
    return path


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(65536), b''):
            digest.update(chunk)
    return digest.hexdigest()


def validate_public(tasks):
    if not isinstance(tasks, list):
        raise ValueError('expected a list of public tasks')
    seen = set()
    for task in tasks:
        if not isinstance(task, dict) or set(task) != {'id', 'split', 'archive', 'archive_sha256', 'prompt', 'source_commit'}:
            raise ValueError('external tasks must contain only public fixture fields')
        ident = task['id']
        if not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', ident) or ident in seen:
            raise ValueError('invalid or duplicate task ID')
        seen.add(ident)
        if (task['split'] not in ('dev', 'holdout') or task['archive'] != ident + '.tar'
                or not re.fullmatch(r'[a-f0-9]{64}', task['archive_sha256'])
                or not re.fullmatch(r'[a-f0-9]{40}', task['source_commit'])
                or not isinstance(task['prompt'], str) or not task['prompt'].strip()):
            raise ValueError('invalid external fixture')


def unpack(archive, work, *, allow_git=False):
    if archive.is_symlink() or not archive.is_file() or archive.stat().st_size > MAX_BYTES:
        raise ValueError('invalid archive file')
    seen = set()
    size = 0
    # Plain tar only. Reject aliasing, special entries, duplicate names and path escapes.
    with tarfile.open(archive, mode='r:') as bundle:
        for member in bundle:
            name = archive_name(member.name)
            if name in seen or len(seen) >= MAX_MEMBERS or (not allow_git and '.git' in name.parts):
                raise ValueError('invalid archive membership')
            seen.add(name)
            size += member.size
            if size > MAX_BYTES or not (member.isfile() or member.isdir()):
                raise ValueError('invalid archive member')
            dest = work / name
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open('xb') as out, bundle.extractfile(member) as src:
                    shutil.copyfileobj(src, out)
                dest.chmod(0o755 if member.mode & 0o111 else 0o644)


def pack(work, archive, *, allow_git=False):
    stage = 'scan'
    size = 0
    file_count = 0
    try:
        paths = sorted(work.rglob('*'))
        file_count = len(paths)
        if file_count > MAX_MEMBERS:
            raise ValueError('too many submission files')
        stage = 'open'
        destination = archive.open('xb')
        try:
            stage = 'write'
            with destination, tarfile.open(fileobj=destination, mode='w:') as bundle:
                for path in paths:
                    rel = path.relative_to(work)
                    if not allow_git and '.git' in rel.parts:
                        continue
                    info = path.lstat()
                    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                        raise ValueError('invalid submission entry')
                    size += info.st_size
                    if size > MAX_BYTES:
                        raise ValueError('submission exceeds size limit')
                    item = tarfile.TarInfo(rel.as_posix())
                    if stat.S_ISDIR(info.st_mode):
                        item.type = tarfile.DIRTYPE
                        item.mode = 0o755
                        bundle.addfile(item)
                    else:
                        item.size = info.st_size
                        item.mode = 0o755 if info.st_mode & 0o111 else 0o644
                        with path.open('rb') as src:
                            bundle.addfile(item, src)
            stage = 'verify_size'
            if archive.stat().st_size > MAX_BYTES:
                raise ValueError('submission tar exceeds size limit')
            stage = 'digest'
            return sha256(archive)
        except BaseException:
            archive.unlink(missing_ok=True)
            raise
    except (OSError, ValueError, tarfile.TarError) as exc:
        free_bytes, total_bytes = _disk_counters(archive.parent)
        diagnostics = {
            'pack_stage': stage,
            'exception_type': type(exc).__name__,
            'errno': getattr(exc, 'errno', None),
            'workspace_file_count': file_count,
            'workspace_bytes': size,
            'dest_free_bytes': free_bytes,
            'dest_total_bytes': total_bytes,
        }
        if isinstance(exc, FileExistsError):
            exc.diagnostics = diagnostics
            raise
        raise PackError(f'pack failed at {stage}: {type(exc).__name__}', diagnostics) from exc


def run_submission(pi, agent, model, thinking, seconds, task, arm, repetition, scratch, env,
                   archive_root, submission_dir, suite, runtime, *, session_candidate=None,
                   codex_bin=None, codex_env=None):
    import codex_adapter
    start = time.monotonic()
    row = {'task': task['id'], 'track': suite, 'arm': arm, 'repetition': repetition,
           'status': 'fixture_invalid', 'failure_category': 'fixture_invalid', 'pi_exit_code': None, 'metrics': None}
    try:
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            root = Path(folder)
            work = root / 'work' if session_candidate else root
            if session_candidate:
                work.mkdir()
            session = root / 'trial.jsonl'
            archive = archive_root / task['archive']
            if archive.is_symlink() or archive.stat().st_size > MAX_BYTES or sha256(archive) != task['archive_sha256']:
                return row
            allow_git = suite == 'tbench'
            unpack(archive, work, allow_git=allow_git)
            row['status'] = row['failure_category'] = 'codex_failed' if arm == 'codex' else 'pi_failed'
            if arm == 'codex':
                _, _, model_id = model.partition('/')
                argv = codex_adapter.build_codex_argv(codex_bin, model_id, thinking, task['prompt'], ephemeral=True)
                run_env = codex_env
            else:
                flags = list(runtime.CLEAN_FLAGS)
                if session_candidate:
                    flags.remove('--no-session')
                    flags.extend(['--session', str(session)])
                if arm == 'behavior_probe':
                    flags.extend(['--extension', str(BEHAVIOR_PROBE)])
                elif arm == 'diff_reviewer':
                    flags.extend(['--extension', str(DIFF_REVIEWER)])
                elif arm == 'contract_check':
                    flags.extend(['--extension', str(CONTRACT_CHECK)])
                argv = [pi, '--agent-dir', str(agent), *flags, '--no-approve', '--mode', 'json',
                        '--tools', 'read,bash,edit,write', '--model', model, '--thinking', thinking, '--', task['prompt']]
                run_env = env
            status, code, stream, timestamps = runtime.command_timed(argv, work, run_env, seconds)
            row['pi_exit_code'] = code
            if status != 'exited':
                row['status'] = row['failure_category'] = status
                return row
            row['metrics'] = (codex_adapter.summarize_codex(stream, line_timestamps=timestamps)
                              if arm == 'codex' else runtime.summarize(stream, line_timestamps=timestamps))
            if row['metrics'].get('rate_limited'):
                row['status'] = row['failure_category'] = 'rate_limited'
                return row
            if code or not row['metrics']['complete']:
                return row
            if arm != 'codex' and session_candidate == 'diff_reviewer':
                merge_review_usage(row['metrics'], session.read_bytes(), runtime.TOKEN_FIELDS)
            elif arm != 'codex' and session_candidate == 'contract_check':
                entries = [json.loads(line) for line in session.read_bytes().split(b'\n') if line]
                row['metrics']['contract_check_attempts'] = intervention_attempts(entries, CONTRACT_KIND)
            row['status'] = row['failure_category'] = 'submission_invalid'
            filename = f'{task["id"]}-{repetition}-{arm}.tar'
            dest_tar = submission_dir / filename
            digest = pack(work, dest_tar, allow_git=allow_git)
            if not dest_tar.is_file() or sha256(dest_tar) != digest:
                dest_tar.unlink(missing_ok=True)
                return row
            row.update(status='submitted', failure_category=None, submission=filename, submission_sha256=digest)
            return row
    except PackError as err:
        row['pack_diagnostics'] = err.diagnostics
        if err.diagnostics.get('errno') == errno.ENOSPC:
            row['status'] = row['failure_category'] = 'pack_enospc'
        return row
    except (OSError, ValueError, TypeError, tarfile.TarError):
        return row
    finally:
        elapsed = round(time.monotonic() - start, 3)
        row['pi_seconds'] = elapsed
        row['wall_seconds'] = elapsed
        metrics = row.get('metrics') or {}
        row['active_seconds'] = metrics.get('active_seconds')
        row['backoff_seconds'] = metrics.get('backoff_seconds')
