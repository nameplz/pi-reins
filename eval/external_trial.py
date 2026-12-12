"""Public-only execution for external benchmark tasks; no hidden data enters Pi's runner (v3)."""
from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import telemetry

MAX_BYTES = 80 * 1024 * 1024
MAX_MEMBERS = 30000


class PackError(ValueError):
    """Structured packaging failure with stage, reason, exception/errno, and workspace/disk counters."""
    def __init__(self, message, diagnostics):
        super().__init__(message)
        self.diagnostics = diagnostics


class PackExistsError(PackError, FileExistsError):
    """Unified PackError subclass for existing destination tarballs (preserves diagnostics & FileExistsError)."""
    def __init__(self, message, diagnostics):
        ValueError.__init__(self, message)
        self.diagnostics = diagnostics
        self.errno = errno.EEXIST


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
    if isinstance(metrics.get('usage_components'), dict):
        metrics['usage_components']['reviewer'] = component
    main = metrics['assistant_reported_tokens']
    merged = {
        key: main[key] + component[key]
        if telemetry.is_nonneg_int(main.get(key)) and telemetry.is_nonneg_int(component.get(key))
        else None
        for key in token_fields
    }
    metrics['assistant_reported_tokens'] = merged
    metrics['observed_tokens'] = telemetry.merge_observed_lower_bound([metrics.get('observed_tokens'), component])
    if any(v is None for v in (merged.get('input'), merged.get('output'), merged.get('totalTokens'))):
        metrics['usage_status'] = 'partial'
    metrics['cache_hit_ratio'] = telemetry.compute_cache_hit_ratio(merged)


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
    allowed_optional = {
        'fixture_version', 'difficulty_band', 'evaluation_role',
        'capabilities', 'primary_endpoint', 'scope_policy',
    }
    required = {'id', 'split', 'archive', 'archive_sha256', 'prompt', 'source_commit'}
    for task in tasks:
        if not isinstance(task, dict) or not required <= set(task) or not (set(task) - required) <= allowed_optional:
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


def _pack_walk_fd(dir_fd, prefix, allow_git, entries, counters):
    """Root-anchored O_NOFOLLOW|O_NONBLOCK walk for pack() — zero lstat-reopen race, zero FIFO hang (#8)."""
    _O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
    _O_DIRECTORY = getattr(os, 'O_DIRECTORY', 0)
    _O_NONBLOCK = getattr(os, 'O_NONBLOCK', 0)
    for name in sorted(os.listdir(dir_fd)):
        if not allow_git and name == '.git':
            continue
        rel = f'{prefix}/{name}' if prefix else name
        st = os.lstat(name, dir_fd=dir_fd)
        if stat.S_ISDIR(st.st_mode):
            counters['dirs'] += 1
            if (counters['files'] + counters['dirs']) > MAX_MEMBERS:
                raise ValueError('too many submission files')
            entries.append(('dir', rel, None, 0o755))
            child_fd = os.open(name, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW, dir_fd=dir_fd)
            try:
                _pack_walk_fd(child_fd, rel, allow_git, entries, counters)
            finally:
                os.close(child_fd)
        elif stat.S_ISREG(st.st_mode):
            file_fd = os.open(name, os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK, dir_fd=dir_fd)
            try:
                fst = os.fstat(file_fd)
                if not stat.S_ISREG(fst.st_mode):
                    raise ValueError('invalid submission entry')
                counters['files'] += 1
                if (counters['files'] + counters['dirs']) > MAX_MEMBERS:
                    raise ValueError('too many submission files')
                buf = bytearray()
                while True:
                    chunk = os.read(file_fd, 65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if counters['bytes'] + len(buf) > MAX_BYTES:
                        raise ValueError('submission exceeds size limit')
                counters['bytes'] += len(buf)
                mode = 0o755 if fst.st_mode & 0o111 else 0o644
                entries.append(('file', rel, bytes(buf), mode))
            finally:
                os.close(file_fd)
        else:
            raise ValueError('invalid submission entry')


def pack(work, archive, *, allow_git=False):
    """Pack workspace into tar via O_NOFOLLOW|O_NONBLOCK single-read + exclusive .part + non-clobber publish."""
    import io
    import workspace as ws_mod
    work = Path(work)
    archive = Path(archive)
    stage = 'scan'
    counters = {'files': 0, 'dirs': 0, 'bytes': 0}
    archive_bytes_written = 0
    free_before, total_bytes = _disk_counters(archive.parent)
    part_path = None
    _O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
    _O_DIRECTORY = getattr(os, 'O_DIRECTORY', 0)
    try:
        if ws_mod._has_symlink_ancestor(work):
            raise ValueError('workspace root or ancestor is a symlink')
        wst = os.lstat(work)
        if not stat.S_ISDIR(wst.st_mode) or stat.S_ISLNK(wst.st_mode):
            raise ValueError('workspace root is not a real directory')
        if archive.exists() or archive.is_symlink():
            stage = 'check_exists'
            raise FileExistsError(errno.EEXIST, 'submission archive already exists', str(archive))

        entries = []
        root_fd = os.open(str(work), os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW)
        try:
            _pack_walk_fd(root_fd, '', allow_git, entries, counters)
        finally:
            os.close(root_fd)

        stage = 'open'
        fd, tmp_name = tempfile.mkstemp(prefix=f'.{archive.name}.', suffix='.part', dir=archive.parent)
        part_path = Path(tmp_name)
        destination = os.fdopen(fd, 'wb')
        try:
            stage = 'write'
            with destination, tarfile.open(fileobj=destination, mode='w:') as bundle:
                for kind, rel, payload, mode in entries:
                    item = tarfile.TarInfo(rel)
                    if kind == 'dir':
                        item.type = tarfile.DIRTYPE
                        item.mode = mode
                        bundle.addfile(item)
                    else:
                        item.size = len(payload)
                        item.mode = mode
                        bundle.addfile(item, io.BytesIO(payload))
            stage = 'verify_size'
            archive_bytes_written = part_path.stat().st_size
            if archive_bytes_written > MAX_BYTES:
                raise ValueError('submission tar exceeds size limit')
            stage = 'digest'
            digest = sha256(part_path)
            stage = 'publish'
            os.link(part_path, archive)
            part_path.unlink(missing_ok=True)
            return digest
        except BaseException:
            try:
                if part_path is not None and part_path.exists():
                    archive_bytes_written = part_path.stat().st_size
            except OSError:
                pass
            if part_path is not None:
                part_path.unlink(missing_ok=True)
            raise
    except (OSError, ValueError, tarfile.TarError) as exc:
        free_after, _ = _disk_counters(archive.parent)
        reason = 'exists' if isinstance(exc, FileExistsError) else (
            'enospc' if getattr(exc, 'errno', None) == errno.ENOSPC else type(exc).__name__.lower()
        )
        diagnostics = {
            'pack_stage': stage,
            'reason': reason,
            'exception_type': type(exc).__name__,
            'errno': getattr(exc, 'errno', None),
            'workspace_file_count': counters['files'],
            'workspace_dir_count': counters['dirs'],
            'workspace_bytes': counters['bytes'],
            'archive_bytes_written': archive_bytes_written,
            'dest_free_bytes': free_after,
            'dest_free_bytes_before': free_before,
            'dest_free_bytes_after': free_after,
            'dest_total_bytes': total_bytes,
        }
        if isinstance(exc, FileExistsError):
            raise PackExistsError(f'pack failed at {stage}: archive exists', diagnostics) from exc
        raise PackError(f'pack failed at {stage}: {type(exc).__name__}', diagnostics) from exc


def run_submission(pi, agent, model, thinking, seconds, task, arm, repetition, scratch, env,
                   archive_root, submission_dir, suite, runtime, *, session_candidate=None,
                   codex_bin=None, codex_env=None, slot_index=None):
    import codex_adapter
    start = time.monotonic()
    setup_seconds = None
    agent_wall_seconds = None
    pack_seconds = None
    row = {
        'slot_index': slot_index,
        'task': task['id'],
        'track': suite,
        'arm': arm,
        'repetition': repetition,
        'status': 'fixture_invalid',
        'execution_status': 'fixture_invalid',
        'failure_category': 'fixture_invalid',
        'pi_exit_code': None,
        'metrics': None,
    }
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
            t_setup0 = time.monotonic()
            unpack(archive, work, allow_git=allow_git)
            setup_seconds = time.monotonic() - t_setup0
            row['status'] = row['execution_status'] = row['failure_category'] = (
                'codex_failed' if arm == 'codex' else 'pi_failed'
            )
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

            capture = runtime.command_capture(argv, work, run_env, seconds)
            agent_wall_seconds = capture.wall_seconds
            row['pi_exit_code'] = capture.exit_code
            row['capture'] = capture.capture_summary()

            # Parse partial or complete telemetry even on timeout/output_limit (P0-3)
            stream = capture.raw_bytes
            timestamps = capture.line_timestamps
            if capture.outcome == 'exited' and capture.has_truncated_tail:
                row['status'] = row['execution_status'] = row['failure_category'] = 'invalid_jsonl'
                return row
            if stream:
                try:
                    row['metrics'] = (
                        codex_adapter.summarize_codex(stream, line_timestamps=timestamps, allow_partial=(capture.outcome != 'exited'))
                        if arm == 'codex'
                        else runtime.summarize(stream, line_timestamps=timestamps, allow_partial=(capture.outcome != 'exited'))
                    )
                    if isinstance(row['metrics'], dict):
                        row['metrics'].pop('thread_id', None)
                except (ValueError, AttributeError, TypeError):
                    if capture.outcome == 'exited':
                        row['status'] = row['execution_status'] = row['failure_category'] = 'invalid_jsonl'
                        return row

            if capture.outcome != 'exited':
                row['status'] = row['execution_status'] = row['failure_category'] = capture.outcome
                return row
            if row['metrics'] is None:
                row['status'] = row['execution_status'] = row['failure_category'] = 'invalid_jsonl'
                return row
            if row['metrics'].get('rate_limited'):
                row['status'] = row['execution_status'] = row['failure_category'] = 'rate_limited'
                return row
            if capture.exit_code or not row['metrics']['complete']:
                return row
            if arm != 'codex' and session_candidate == 'diff_reviewer':
                merge_review_usage(row['metrics'], session.read_bytes(), runtime.TOKEN_FIELDS)
            elif arm != 'codex' and session_candidate == 'contract_check':
                entries = [json.loads(line) for line in session.read_bytes().split(b'\n') if line]
                row['metrics']['contract_check_attempts'] = intervention_attempts(entries, CONTRACT_KIND)

            row['status'] = row['execution_status'] = row['failure_category'] = 'submission_invalid'
            filename = f'{task["id"]}-{repetition}-{arm}.tar'
            dest_tar = submission_dir / filename
            t_pack0 = time.monotonic()
            digest = pack(work, dest_tar, allow_git=allow_git)
            pack_seconds = time.monotonic() - t_pack0
            if not dest_tar.is_file() or sha256(dest_tar) != digest:
                dest_tar.unlink(missing_ok=True)
                return row
            row.update(
                status='submitted',
                execution_status='submitted',
                failure_category=None,
                submission=filename,
                submission_sha256=digest,
            )
            return row
    except PackError as err:
        row['pack_diagnostics'] = err.diagnostics
        if err.diagnostics.get('errno') == errno.ENOSPC:
            row['status'] = row['execution_status'] = row['failure_category'] = 'pack_enospc'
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
        row['usage_status'] = metrics.get('usage_status', 'missing' if row.get('metrics') is None else 'complete')
        row['timing'] = telemetry.build_timing_dict(
            setup_seconds=setup_seconds,
            agent_wall_seconds=agent_wall_seconds,
            active_seconds=metrics.get('active_seconds'),
            observed_backoff_seconds=metrics.get('backoff_seconds'),
            pack_seconds=pack_seconds,
            end_to_end_seconds=elapsed,
        )
