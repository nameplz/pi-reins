"""Public-only execution for external benchmark tasks; no hidden data enters Pi's runner."""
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
BEHAVIOR_PROBE = Path(__file__).resolve().parent / 'candidates/behavior-probe.ts'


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
    size = 0
    paths = sorted(work.rglob('*'))
    if len(paths) > MAX_MEMBERS:
        raise ValueError('too many submission files')
    destination = archive.open('xb')
    try:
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
        if archive.stat().st_size > MAX_BYTES:
            raise ValueError('submission tar exceeds size limit')
        return sha256(archive)
    except BaseException:
        archive.unlink(missing_ok=True)
        raise


def run_submission(pi, agent, model, thinking, seconds, task, arm, repetition, scratch, env,
                   archive_root, submission_dir, suite, runtime):
    start = time.monotonic()
    row = {'task': task['id'], 'track': suite, 'arm': arm, 'repetition': repetition,
           'status': 'fixture_invalid', 'failure_category': 'fixture_invalid', 'pi_exit_code': None, 'metrics': None}
    try:
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            work = Path(folder)
            archive = archive_root / task['archive']
            if archive.is_symlink() or archive.stat().st_size > MAX_BYTES or sha256(archive) != task['archive_sha256']:
                return row
            allow_git = suite == 'tbench'
            unpack(archive, work, allow_git=allow_git)
            row['status'] = row['failure_category'] = 'pi_failed'
            flags = ['--extension', str(BEHAVIOR_PROBE)] if arm == 'behavior_probe' else []
            argv = [pi, '--agent-dir', str(agent), *runtime.CLEAN_FLAGS, *flags, '--no-approve', '--mode', 'json',
                    '--tools', 'read,bash,edit,write', '--model', model, '--thinking', thinking, '--', task['prompt']]
            status, code, stream = runtime.command(argv, work, env, seconds)
            row['pi_exit_code'] = code
            if status != 'exited':
                row['status'] = row['failure_category'] = status
                return row
            row['metrics'] = runtime.summarize(stream)
            if code or not row['metrics']['complete']:
                return row
            row['status'] = row['failure_category'] = 'submission_invalid'
            filename = f'{task["id"]}-{repetition}-{arm}.tar'
            digest = pack(work, submission_dir / filename, allow_git=allow_git)
            row.update(status='submitted', failure_category=None, submission=filename, submission_sha256=digest)
            return row
    except (OSError, ValueError, TypeError, tarfile.TarError):
        return row
    finally:
        row['pi_seconds'] = round(time.monotonic() - start, 3)
