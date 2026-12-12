#!/usr/bin/env python3
"""Merge sharded or single-slot JSONL runs against a canonical v3 plan."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plan as plan_mod


def _expand_input_paths(input_paths: list[Path], *, exclude_attempts: bool = False) -> list[Path]:
    """Expand any directory arguments in --inputs/--parts deterministically to sorted *.jsonl files (#29)."""
    expanded: list[Path] = []
    for p in input_paths:
        path = Path(p)
        if path.is_dir():
            found = sorted(
                f for f in path.glob('*.jsonl')
                if f.is_file() and not f.is_symlink()
                and not (exclude_attempts and f.name.endswith('.attempts.jsonl'))
            )
            if not found:
                raise ValueError(f'no .jsonl shard files found in directory: {path}')
            expanded.extend(found)
        else:
            expanded.append(path)
    return expanded


def merge_runs(
    plan_obj: dict[str, Any],
    input_paths: list[Path],
    output_path: Path,
    *,
    submission_dir: Path | None = None,
    allow_incomplete: bool = False,
    attempts_paths: list[Path] | None = None,
    attempts_output: Path | None = None,
) -> dict[str, Any]:
    """Validate and merge shard JSONL files into a single canonical-order JSONL (atomic publish)."""
    import os
    import tempfile
    plan_mod.validate_plan(plan_obj)
    if not input_paths:
        raise ValueError('at least one input JSONL file is required')
    resolved_inputs = _expand_input_paths(input_paths, exclude_attempts=True)

    rows_by_slot: dict[int, dict[str, Any]] = {}
    for path in resolved_inputs:
        raw_bytes = Path(path).read_bytes()
        if raw_bytes and not raw_bytes.endswith(b'\n'):
            raise ValueError(f'truncated final line (missing trailing LF) in {path}')
        raw_text = raw_bytes.decode('utf-8')
        lines = [line for line in raw_text.splitlines() if line.strip()]
        if not lines:
            raise ValueError(f'empty input JSONL: {path}')
        header = json.loads(lines[0])
        plan_mod.validate_header(header, plan_obj)
        shard_slots = set(header['executed_slots']) if header.get('executed_slots') is not None else None
        for line_no, line in enumerate(lines[1:], start=2):
            try:
                row = json.loads(line)
            except json.JSONDecodeError as err:
                raise ValueError(f'malformed JSON in {path}:{line_no}: {err}') from err
            slot_index, key = plan_mod.validate_slot(
                row, plan_obj, executed_slots=shard_slots, require_slot_index=True,
            )
            if slot_index in rows_by_slot:
                raise ValueError(f'duplicate slot {slot_index} {key!r} encountered in {path}')
            if row.get('status') == 'submitted':
                if submission_dir is None:
                    raise ValueError(
                        f'submission_dir is required when merging submitted row at slot {slot_index} ({key!r})'
                    )
                plan_mod.validate_submission_file(row, submission_dir)
            row_copy = dict(row)
            row_copy['slot_index'] = slot_index
            rows_by_slot[slot_index] = row_copy

    expected_total = len(plan_obj['schedule'])
    missing_slots = [idx for idx in range(expected_total) if idx not in rows_by_slot]
    if missing_slots and not allow_incomplete:
        raise ValueError(f'incomplete merge: missing {len(missing_slots)} slots: {missing_slots[:10]}')

    merged_header = dict(plan_obj)
    merged_header['type'] = 'experiment'
    merged_header['merged_from'] = [str(p) for p in resolved_inputs]
    merged_header['complete'] = len(missing_slots) == 0
    merged_header['missing_slots'] = missing_slots

    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Validate attempts BEFORE publishing merged output atomically (#11)
    all_attempts: list[dict[str, Any]] = []
    attempts_by_slot: dict[int, list[dict[str, Any]]] = {}
    merged_attempts = 0
    if attempts_paths:
        seen_attempt_keys: set[tuple[int, int]] = set()
        for ap in _expand_input_paths(attempts_paths):
            ap_path = Path(ap)
            if not ap_path.is_file() or ap_path.is_symlink():
                raise ValueError(f'attempt ledger file missing or invalid: {ap_path}')
            raw_a = ap_path.read_bytes()
            if raw_a and not raw_a.endswith(b'\n'):
                raise ValueError(f'truncated attempt ledger (missing trailing LF): {ap_path}')
            for line_no, line in enumerate(raw_a.decode('utf-8').splitlines(), start=1):
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get('type') != 'attempt':
                    raise ValueError(f'invalid attempt record type in {ap_path}:{line_no}')
                if rec.get('plan_hash') != plan_obj['plan_hash']:
                    raise ValueError(f'attempt ledger plan_hash mismatch in {ap_path}:{line_no}')
                s_idx, _ = plan_mod.validate_slot(rec, plan_obj, require_slot_index=True)
                att_num = rec.get('attempt')
                if type(att_num) is not int or att_num < 1:
                    raise ValueError(f'invalid attempt number {att_num!r} in {ap_path}:{line_no}')
                if (s_idx, att_num) in seen_attempt_keys:
                    raise ValueError(f'duplicate attempt ({s_idx}, {att_num}) in {ap_path}:{line_no}')
                seen_attempt_keys.add((s_idx, att_num))
                attempts_by_slot.setdefault(s_idx, []).append(rec)
                all_attempts.append(rec)
        for s_idx, recs in attempts_by_slot.items():
            ordered = sorted(r['attempt'] for r in recs)
            if ordered != list(range(1, len(ordered) + 1)):
                raise ValueError(f'non-contiguous attempt numbers for slot {s_idx}: {ordered!r}')
        all_attempts.sort(key=lambda r: (r['slot_index'], r['attempt']))
        merged_attempts = len(all_attempts)

    # For v3 complete runs, every merged slot must have matching ledger coverage (#11)
    ledger_complete = bool(attempts_paths) and bool(all_attempts)
    if ledger_complete:
        for s_idx, row in rows_by_slot.items():
            slot_recs = sorted(attempts_by_slot.get(s_idx, []), key=lambda r: r['attempt'])
            if not slot_recs:
                ledger_complete = False
                if not allow_incomplete:
                    raise ValueError(f'missing attempt ledger records for slot {s_idx}')
                break
            att_count = row.get('attempt_count')
            if att_count is not None and att_count != len(slot_recs):
                raise ValueError(
                    f'attempt_count mismatch for slot {s_idx}: row={att_count}, ledger={len(slot_recs)}'
                )
    elif not allow_incomplete:
        raise ValueError('v3 complete merge requires --attempts ledger files covering all slots (or pass --allow-incomplete)')

    is_complete = (len(missing_slots) == 0) and ledger_complete
    merged_header['complete'] = is_complete
    merged_header['ledger_complete'] = ledger_complete

    # Atomic publish of merged JSONL
    fd, tmp_out = tempfile.mkstemp(prefix='.merge-', suffix='.jsonl', dir=output_path.parent)
    tmp_path = Path(tmp_out)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            out.write(json.dumps(merged_header, allow_nan=False) + '\n')
            for idx in range(expected_total):
                if idx in rows_by_slot:
                    out.write(json.dumps(rows_by_slot[idx], allow_nan=False) + '\n')
            out.flush()
            os.fsync(out.fileno())
        tmp_path.replace(output_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    if attempts_paths and attempts_output is not None:
        attempts_output.parent.mkdir(parents=True, exist_ok=True)
        afd, atmp = tempfile.mkstemp(prefix='.merge-att-', suffix='.jsonl', dir=attempts_output.parent)
        atmp_path = Path(atmp)
        try:
            with os.fdopen(afd, 'w', encoding='utf-8') as aout:
                for rec in all_attempts:
                    aout.write(json.dumps(rec, allow_nan=False) + '\n')
                aout.flush()
                os.fsync(aout.fileno())
            atmp_path.replace(attempts_output)
        except BaseException:
            atmp_path.unlink(missing_ok=True)
            raise

    return {
        'plan_hash': plan_obj['plan_hash'],
        'grade_mode': plan_obj['grade_mode'],
        'planned_slots': expected_total,
        'merged_slots': len(rows_by_slot),
        'missing_slots': missing_slots,
        'complete': is_complete,
        'ledger_complete': ledger_complete,
        'merged_attempts': merged_attempts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Merge sharded v3 experiment JSONL runs against a canonical plan.')
    parser.add_argument('--plan', type=Path, required=True, help='Canonical plan.json generated by eval/run.py --plan-only')
    parser.add_argument('--inputs', '--parts', dest='inputs', type=Path, nargs='+', required=True,
                        help='Input JSONL shard files')
    parser.add_argument('--output', type=Path, required=True, help='Merged output JSONL file')
    parser.add_argument('--submission-dir', '--submissions', dest='submission_dir', type=Path, default=None,
                        help='Verify submitted tar SHA-256s in this directory (required when merging submitted rows)')
    parser.add_argument('--allow-incomplete', action='store_true', help='Allow missing slots in merged output')
    parser.add_argument('--attempts-inputs', type=Path, nargs='*', default=None, help='Optional attempt ledger JSONL files to merge')
    parser.add_argument('--attempts-output', type=Path, default=None, help='Merged attempt ledger output path')
    args = parser.parse_args(argv)
    plan_obj = plan_mod.load_plan(args.plan)
    summary = merge_runs(
        plan_obj,
        args.inputs,
        args.output,
        submission_dir=args.submission_dir,
        allow_incomplete=args.allow_incomplete,
        attempts_paths=args.attempts_inputs,
        attempts_output=args.attempts_output,
    )
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
