#!/usr/bin/env python3
"""Atomic per-slot submission export, exclusive temp file, fsynced receipt+dir before delete, idempotent retry (#14)."""
from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plan as plan_mod

MAX_BYTES = plan_mod.MAX_SUBMISSION_BYTES


def _fsync_dir(directory: Path) -> None:
    try:
        dfd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def _write_receipt_fsync(receipt_path: Path, receipt: dict[str, Any]) -> None:
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    with receipt_path.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(receipt, allow_nan=False) + '\n')
        handle.flush()
        os.fsync(handle.fileno())
    _fsync_dir(receipt_path.parent)


def _publish_or_verify_idempotent(part_path: Path, final_path: Path, expected_sha256: str) -> None:
    """Publish via non-clobber os.link; allow idempotent retry ONLY if final_path already has identical SHA-256."""
    try:
        os.link(part_path, final_path)
    except FileExistsError:
        if final_path.is_symlink() or not final_path.is_file() or plan_mod.sha256_file(final_path) != expected_sha256:
            raise
    finally:
        part_path.unlink(missing_ok=True)
    _fsync_dir(final_path.parent)


def _require_cleanup_metadata(plan_hash: str | None, slot_index: int | None, receipt_path: Path | None) -> None:
    if not isinstance(plan_hash, str) or not plan_mod.HEX64_RE.match(plan_hash):
        raise ValueError('valid 64-hex plan_hash is required when removing source/remote submission')
    if type(slot_index) is not int or slot_index < 0:
        raise ValueError('valid int slot_index is required when removing source/remote submission')
    if receipt_path is None:
        raise ValueError('receipt_path is required when removing source/remote submission')


def export_local_submission(
    src_tar: Path,
    dest_dir: Path,
    *,
    expected_sha256: str,
    task: str,
    repetition: int,
    arm: str,
    plan_hash: str | None = None,
    slot_index: int | None = None,
    receipt_path: Path | None = None,
    remove_source: bool = False,
) -> dict[str, Any]:
    """Copy submission via exclusive temp file, verify SHA-256, non-clobber/idempotent publish, fsync receipt+dir, then clean."""
    if remove_source:
        _require_cleanup_metadata(plan_hash, slot_index, receipt_path)

    expected_name = plan_mod.expected_submission_filename(task, repetition, arm)
    src_tar = Path(src_tar)
    if src_tar.is_symlink() or not src_tar.is_file():
        raise ValueError(f'source submission missing or symlink: {src_tar}')
    if src_tar.name != expected_name:
        raise ValueError(f'source filename {src_tar.name!r} does not match expected {expected_name!r}')
    src_size = src_tar.stat().st_size
    if src_size <= 0 or src_size > MAX_BYTES:
        raise ValueError(f'source submission size {src_size} out of bounds')

    dest_dir = Path(dest_dir)
    if dest_dir.is_symlink():
        raise ValueError(f'destination directory is a symlink: {dest_dir}')
    dest_dir.mkdir(parents=True, exist_ok=True)
    final_path = dest_dir / expected_name

    # Reject receipt_path colliding with either src_tar or final_path (#14)
    if receipt_path is not None:
        rp = Path(receipt_path)
        rp_res = rp.resolve()
        if (rp_res == src_tar.resolve() or rp_res == final_path.resolve()
                or (rp.exists() and src_tar.exists() and os.path.samefile(rp, src_tar))
                or (rp.exists() and final_path.exists() and os.path.samefile(rp, final_path))):
            raise ValueError('receipt_path must be distinct from src_tar and destination tar')

    # Idempotent retry if final_path already published with exact same SHA-256 (#14)
    if final_path.exists() or final_path.is_symlink():
        if final_path.is_symlink() or not final_path.is_file() or plan_mod.sha256_file(final_path) != expected_sha256:
            raise FileExistsError(f'destination submission already exists with different content: {final_path}')
        actual_sha = expected_sha256
        size_bytes = final_path.stat().st_size
    else:
        fd, tmp_name = tempfile.mkstemp(prefix=f'.{expected_name}.', suffix='.part', dir=dest_dir)
        part_path = Path(tmp_name)
        try:
            with os.fdopen(fd, 'wb') as out, src_tar.open('rb') as src:
                shutil.copyfileobj(src, out)
                out.flush()
                os.fsync(out.fileno())
            size_bytes = part_path.stat().st_size
            if size_bytes <= 0 or size_bytes > MAX_BYTES:
                raise ValueError(f'copied submission size {size_bytes} out of bounds')
            actual_sha = plan_mod.sha256_file(part_path)
            if actual_sha != expected_sha256:
                raise ValueError(
                    f'exported submission SHA-256 mismatch for {expected_name}: '
                    f'expected {expected_sha256}, got {actual_sha}'
                )
            _publish_or_verify_idempotent(part_path, final_path, expected_sha256)
        except BaseException:
            part_path.unlink(missing_ok=True)
            raise

    receipt: dict[str, Any] = {
        'type': 'export_receipt',
        'plan_hash': plan_hash,
        'slot_index': slot_index,
        'task': task,
        'repetition': repetition,
        'arm': arm,
        'submission': expected_name,
        'sha256': actual_sha,
        'bytes': size_bytes,
        'source_cleaned': False,
        'exported_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    if receipt_path is not None:
        _write_receipt_fsync(receipt_path, receipt)

    if remove_source:
        same_file = (
            src_tar.resolve() == final_path.resolve()
            or (src_tar.exists() and final_path.exists() and os.path.samefile(src_tar, final_path))
        )
        if not same_file:
            if plan_mod.sha256_file(final_path) != expected_sha256:
                raise RuntimeError('post-publish SHA-256 verification failed; aborting source cleanup')
            if plan_mod.sha256_file(src_tar) != expected_sha256:
                raise RuntimeError('source submission changed before cleanup; aborting unlink')
            src_tar.unlink()
            _fsync_dir(src_tar.parent)
            receipt['source_cleaned'] = True

    return receipt


def export_docker_submission(
    container: str,
    remote_path: str,
    dest_dir: Path,
    *,
    expected_sha256: str,
    task: str,
    repetition: int,
    arm: str,
    plan_hash: str | None = None,
    slot_index: int | None = None,
    receipt_path: Path | None = None,
    remove_remote: bool = True,
) -> dict[str, Any]:
    """Stream submission tar from Docker container via exclusive temp file, verify SHA & path, fsync receipt, then clean."""
    if remove_remote:
        _require_cleanup_metadata(plan_hash, slot_index, receipt_path)

    expected_name = plan_mod.expected_submission_filename(task, repetition, arm)
    remote_posix = PurePosixPath(remote_path)
    if not remote_posix.is_absolute() or '..' in remote_posix.parts or remote_posix.name != expected_name:
        raise ValueError(f'remote_path {remote_path!r} does not match expected submission {expected_name!r}')

    dest_dir = Path(dest_dir)
    if dest_dir.is_symlink():
        raise ValueError(f'destination directory is a symlink: {dest_dir}')
    dest_dir.mkdir(parents=True, exist_ok=True)
    final_path = dest_dir / expected_name

    if final_path.exists() or final_path.is_symlink():
        if final_path.is_symlink() or not final_path.is_file() or plan_mod.sha256_file(final_path) != expected_sha256:
            raise FileExistsError(f'destination submission already exists with different content: {final_path}')
        actual_sha = expected_sha256
        size_bytes = final_path.stat().st_size
    else:
        fd, tmp_name = tempfile.mkstemp(prefix=f'.{expected_name}.', suffix='.part', dir=dest_dir)
        part_path = Path(tmp_name)
        try:
            with os.fdopen(fd, 'wb') as out:
                proc = subprocess.run(
                    ['docker', 'exec', container, 'sh', '-ec',
                     'test -f "$1" && test ! -L "$1" && cat "$1"', '_', remote_path],
                    stdout=out,
                    stderr=subprocess.PIPE,
                    check=False,
                )
                if proc.returncode != 0:
                    raise RuntimeError(f'docker exec cat failed ({proc.returncode}): {proc.stderr.decode(errors="replace")}')
                out.flush()
                os.fsync(out.fileno())
            size_bytes = part_path.stat().st_size
            if size_bytes <= 0 or size_bytes > MAX_BYTES:
                raise ValueError(f'docker export size {size_bytes} out of bounds')
            actual_sha = plan_mod.sha256_file(part_path)
            if actual_sha != expected_sha256:
                raise ValueError(
                    f'docker export SHA-256 mismatch for {expected_name}: '
                    f'expected {expected_sha256}, got {actual_sha}'
                )
            _publish_or_verify_idempotent(part_path, final_path, expected_sha256)
        except BaseException:
            part_path.unlink(missing_ok=True)
            raise

    receipt: dict[str, Any] = {
        'type': 'export_receipt',
        'plan_hash': plan_hash,
        'slot_index': slot_index,
        'container': container,
        'remote_path': remote_path,
        'task': task,
        'repetition': repetition,
        'arm': arm,
        'submission': expected_name,
        'sha256': actual_sha,
        'bytes': size_bytes,
        'source_cleaned': False,
        'exported_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    if receipt_path is not None:
        _write_receipt_fsync(receipt_path, receipt)

    if remove_remote:
        # Verify remote file SHA-256 matches before unlinking (#14)
        rm = subprocess.run(
            ['docker', 'exec', container, 'sh', '-ec',
             'test -f "$1" && test ! -L "$1" && echo "$2  $1" | sha256sum -c - >/dev/null && rm -f "$1"',
             '_', remote_path, expected_sha256],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        receipt['source_cleaned'] = rm.returncode == 0

    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Export and SHA-256 verify a single submission tar.')
    parser.add_argument('--src', type=Path, help='Local source tar path')
    parser.add_argument('--container', help='Docker container name (mutually exclusive with --src)')
    parser.add_argument('--remote-path', help='Remote tar path inside container')
    parser.add_argument('--dest-dir', type=Path, required=True, help='Host destination directory')
    parser.add_argument('--expected-sha256', required=True)
    parser.add_argument('--task', required=True)
    parser.add_argument('--repetition', type=int, required=True)
    parser.add_argument('--arm', required=True)
    parser.add_argument('--plan-hash', default=None)
    parser.add_argument('--slot-index', type=int, default=None)
    parser.add_argument('--receipt', type=Path, default=None)
    parser.add_argument('--cleanup', action='store_true', help='Delete source tar only after verified export and receipt sync')
    args = parser.parse_args(argv)
    if args.src:
        receipt = export_local_submission(
            args.src, args.dest_dir,
            expected_sha256=args.expected_sha256,
            task=args.task, repetition=args.repetition, arm=args.arm,
            plan_hash=args.plan_hash, slot_index=args.slot_index,
            receipt_path=args.receipt, remove_source=args.cleanup,
        )
    elif args.container and args.remote_path:
        receipt = export_docker_submission(
            args.container, args.remote_path, args.dest_dir,
            expected_sha256=args.expected_sha256,
            task=args.task, repetition=args.repetition, arm=args.arm,
            plan_hash=args.plan_hash, slot_index=args.slot_index,
            receipt_path=args.receipt, remove_remote=args.cleanup,
        )
    else:
        parser.error('provide either --src or (--container and --remote-path)')
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
