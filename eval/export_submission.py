#!/usr/bin/env python3
"""Atomic per-slot submission export, SHA-256 verification, receipt logging, and safe cleanup (P2-1)."""
from __future__ import annotations

import argparse
import datetime
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plan as plan_mod


def export_local_submission(
    src_tar: Path,
    dest_dir: Path,
    *,
    expected_sha256: str,
    task: str,
    repetition: int,
    arm: str,
    receipt_path: Path | None = None,
    remove_source: bool = False,
) -> dict[str, Any]:
    """Copy a submission tar via .part, verify SHA-256, atomically publish, write receipt, then optionally clean source."""
    expected_name = plan_mod.expected_submission_filename(task, repetition, arm)
    src_tar = Path(src_tar)
    if src_tar.is_symlink() or not src_tar.is_file():
        raise ValueError(f'source submission missing or symlink: {src_tar}')
    if src_tar.name != expected_name:
        raise ValueError(f'source filename {src_tar.name!r} does not match expected {expected_name!r}')

    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    final_path = dest_dir / expected_name
    part_path = dest_dir / f'.{expected_name}.part'

    if final_path.exists() or final_path.is_symlink():
        raise FileExistsError(f'destination submission already exists: {final_path}')

    try:
        shutil.copyfile(src_tar, part_path)
        actual_sha = plan_mod.sha256_file(part_path)
        if actual_sha != expected_sha256:
            raise ValueError(
                f'exported submission SHA-256 mismatch for {expected_name}: '
                f'expected {expected_sha256}, got {actual_sha}'
            )
        size_bytes = part_path.stat().st_size
        part_path.replace(final_path)
    except BaseException:
        part_path.unlink(missing_ok=True)
        raise

    cleaned = False
    if remove_source:
        # Remove source ONLY after final_path is atomically published and SHA-verified
        if plan_mod.sha256_file(final_path) != expected_sha256:
            raise RuntimeError('post-publish SHA-256 verification failed; aborting source cleanup')
        src_tar.unlink()
        cleaned = True

    receipt: dict[str, Any] = {
        'type': 'export_receipt',
        'task': task,
        'repetition': repetition,
        'arm': arm,
        'submission': expected_name,
        'sha256': actual_sha,
        'bytes': size_bytes,
        'source_cleaned': cleaned,
        'exported_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    if receipt_path is not None:
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        with receipt_path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(receipt, allow_nan=False) + '\n')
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
    receipt_path: Path | None = None,
    remove_remote: bool = True,
) -> dict[str, Any]:
    """Stream a submission tar out of a Docker container, verify SHA-256, publish atomically, then clean remote."""
    expected_name = plan_mod.expected_submission_filename(task, repetition, arm)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    final_path = dest_dir / expected_name
    part_path = dest_dir / f'.{expected_name}.part'

    if final_path.exists() or final_path.is_symlink():
        raise FileExistsError(f'destination submission already exists: {final_path}')

    try:
        with part_path.open('wb') as out:
            proc = subprocess.run(
                ['docker', 'exec', container, 'cat', remote_path],
                stdout=out,
                stderr=subprocess.PIPE,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(f'docker exec cat failed ({proc.returncode}): {proc.stderr.decode(errors="replace")}')
        actual_sha = plan_mod.sha256_file(part_path)
        if actual_sha != expected_sha256:
            raise ValueError(
                f'docker export SHA-256 mismatch for {expected_name}: '
                f'expected {expected_sha256}, got {actual_sha}'
            )
        size_bytes = part_path.stat().st_size
        part_path.replace(final_path)
    except BaseException:
        part_path.unlink(missing_ok=True)
        raise

    cleaned = False
    if remove_remote:
        rm = subprocess.run(
            ['docker', 'exec', container, 'rm', '-f', remote_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        cleaned = rm.returncode == 0

    receipt: dict[str, Any] = {
        'type': 'export_receipt',
        'container': container,
        'remote_path': remote_path,
        'task': task,
        'repetition': repetition,
        'arm': arm,
        'submission': expected_name,
        'sha256': actual_sha,
        'bytes': size_bytes,
        'source_cleaned': cleaned,
        'exported_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    if receipt_path is not None:
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        with receipt_path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(receipt, allow_nan=False) + '\n')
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
    parser.add_argument('--receipt', type=Path, default=None)
    parser.add_argument('--cleanup', action='store_true', help='Delete source tar only after verified export')
    args = parser.parse_args(argv)
    if args.src:
        receipt = export_local_submission(
            args.src, args.dest_dir,
            expected_sha256=args.expected_sha256,
            task=args.task, repetition=args.repetition, arm=args.arm,
            receipt_path=args.receipt, remove_source=args.cleanup,
        )
    elif args.container and args.remote_path:
        receipt = export_docker_submission(
            args.container, args.remote_path, args.dest_dir,
            expected_sha256=args.expected_sha256,
            task=args.task, repetition=args.repetition, arm=args.arm,
            receipt_path=args.receipt, remove_remote=args.cleanup,
        )
    else:
        parser.error('provide either --src or (--container and --remote-path)')
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
