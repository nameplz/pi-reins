#!/usr/bin/env python3
"""Canonical experiment plan generation, hashing, and slot validation (v3)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

PLAN_SCHEMA = 1
METRICS_SCHEMA = 3

RUNNER_BUNDLE_FILES = (
    'run.py',
    'plan.py',
    'workspace.py',
    'telemetry.py',
    'codex_adapter.py',
    'external_trial.py',
    'stateful_trial.py',
    'compaction_trial.py',
    'merge_runs.py',
    'export_submission.py',
)

GRADER_BUNDLE_FILES = (
    'external_grade.py',
    'grade_external_batch.py',
    'swebench_contracts.py',
    'pytest_results.py',
    'workspace.py',
)

PLAN_HASH_FIELDS = (
    'plan_schema',
    'metrics_schema',
    'pi',
    'codex',
    'model',
    'thinking',
    'suite',
    'split',
    'repeats',
    'seconds_per_invocation',
    'trial_seconds',
    'retry_policy',
    'arms',
    'force_compact',
    'task_ids',
    'task_fingerprints',
    'fixtures_sha256',
    'template_sha256',
    'candidate_sha256',
    'scope_policy_sha256',
    'runner_bundle_sha256',
    'grader_sha256',
    'environment',
    'schedule',
)

# Legacy v2 hash keys kept for backward-compatible validation of v2 JSONL headers when needed.
LEGACY_V2_PLAN_HASH_KEYS = (
    'pi', 'codex', 'model', 'thinking', 'suite', 'split', 'repeats',
    'seconds_per_run', 'arms', 'task_ids', 'fixtures_sha256', 'force_compact',
)

SAFE_SUBMISSION_RE = re.compile(r'^[A-Za-z0-9._-]+-\d+-[A-Za-z0-9._-]+\.tar$')


def canonical_json(obj: Any) -> str:
    """Serialize obj to deterministic, NaN-free canonical JSON."""
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def compute_bundle_sha256(eval_dir: Path, filenames: tuple[str, ...]) -> dict[str, str]:
    bundle: dict[str, str] = {}
    for name in sorted(filenames):
        target = eval_dir / name
        if target.is_file() and not target.is_symlink():
            bundle[name] = sha256_file(target)
    return bundle


def compute_runner_bundle_sha256(eval_dir: Path) -> dict[str, str]:
    return compute_bundle_sha256(eval_dir, RUNNER_BUNDLE_FILES)


def compute_grader_bundle_sha256(eval_dir: Path) -> dict[str, str]:
    return compute_bundle_sha256(eval_dir, GRADER_BUNDLE_FILES)


def task_fingerprint(task: dict[str, Any]) -> dict[str, Any]:
    """Compute a deterministic fingerprint of a task's public contract and inputs."""
    fp: dict[str, Any] = {'id': task['id']}
    if 'prompt' in task:
        fp['prompt_sha256'] = sha256_bytes(str(task['prompt']).encode('utf-8'))
    if 'turns' in task:
        fp['turns_sha256'] = sha256_bytes(canonical_json(task['turns']).encode('utf-8'))
    if 'archive_sha256' in task:
        fp['archive_sha256'] = task['archive_sha256']
    if 'source_commit' in task:
        fp['source_commit'] = task['source_commit']
    if 'editable' in task:
        fp['editable'] = sorted(task['editable'])
    if 'files' in task and isinstance(task['files'], dict):
        fp['files_sha256'] = sha256_bytes(canonical_json(task['files']).encode('utf-8'))
    if 'fixture_version' in task:
        fp['fixture_version'] = task['fixture_version']
    return fp


def build_schedule(
    tasks: list[dict[str, Any]],
    repeats: int,
    *,
    stock_only: bool = False,
    candidate: str = 'prompt',
) -> list[dict[str, Any]]:
    """Build deterministic alternating paired schedule with explicit slot indices."""
    schedule: list[dict[str, Any]] = []
    slot_index = 0
    for repetition in range(1, repeats + 1):
        for index, task in enumerate(tasks):
            if stock_only:
                arms = ['stock']
            elif (index + repetition) % 2:
                arms = ['stock', candidate]
            else:
                arms = [candidate, 'stock']
            for arm in arms:
                schedule.append({
                    'slot_index': slot_index,
                    'task': task['id'],
                    'repetition': repetition,
                    'arm': arm,
                })
                slot_index += 1
    return schedule


def compute_plan_hash(plan_or_header: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 identity for a v3 plan or experiment header."""
    if plan_or_header.get('plan_schema') == PLAN_SCHEMA or plan_or_header.get('metrics_schema') == METRICS_SCHEMA:
        canonical = {k: plan_or_header.get(k) for k in PLAN_HASH_FIELDS}
        return sha256_bytes(canonical_json(canonical).encode('utf-8'))
    # Legacy v2 fallback
    canonical = {k: plan_or_header.get(k) for k in LEGACY_V2_PLAN_HASH_KEYS}
    return sha256_bytes(canonical_json(canonical).encode('utf-8'))


def build_plan(
    *,
    pi_version: str,
    codex_version: str | None,
    model: str,
    thinking: str,
    suite: str,
    split: str,
    repeats: int,
    seconds_per_invocation: int,
    trial_seconds: int | None,
    retry_rate_limit: int,
    rate_limit_wait: int,
    arms: list[str],
    force_compact: bool | None,
    tasks: list[dict[str, Any]],
    fixtures_sha256: str,
    template_sha256: str,
    candidate_sha256: Any,
    scope_policy_sha256: str,
    eval_dir: Path,
    environment: dict[str, Any] | None = None,
    stock_only: bool = False,
    candidate: str = 'prompt',
) -> dict[str, Any]:
    """Create a complete canonical v3 experiment plan."""
    schedule = build_schedule(tasks, repeats, stock_only=stock_only, candidate=candidate)
    plan_obj: dict[str, Any] = {
        'type': 'experiment',
        'plan_schema': PLAN_SCHEMA,
        'metrics_schema': METRICS_SCHEMA,
        'pi': pi_version,
        'codex': codex_version,
        'model': model,
        'thinking': thinking,
        'suite': suite,
        'split': split,
        'repeats': repeats,
        'seconds_per_invocation': seconds_per_invocation,
        'seconds_per_run': seconds_per_invocation,
        'trial_seconds': trial_seconds,
        'retry_policy': {
            'retry_rate_limit': retry_rate_limit,
            'rate_limit_wait': rate_limit_wait,
        },
        'arms': list(arms),
        'force_compact': force_compact,
        'task_ids': [t['id'] for t in tasks],
        'task_fingerprints': {t['id']: task_fingerprint(t) for t in tasks},
        'fixtures_sha256': fixtures_sha256,
        'template_sha256': template_sha256,
        'candidate_sha256': candidate_sha256,
        'scope_policy_sha256': scope_policy_sha256,
        'runner_bundle_sha256': compute_runner_bundle_sha256(eval_dir),
        'grader_sha256': compute_grader_bundle_sha256(eval_dir),
        'environment': environment or {},
        'schedule': schedule,
        'planned_runs': len(schedule),
    }
    plan_obj['plan_hash'] = compute_plan_hash(plan_obj)
    return plan_obj


def validate_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Validate plan structure and recalculate plan_hash from canonical fields."""
    if not isinstance(plan, dict):
        raise ValueError('plan must be a JSON object')
    if plan.get('plan_schema') != PLAN_SCHEMA:
        raise ValueError(f'unsupported plan_schema: {plan.get("plan_schema")!r}')
    if plan.get('metrics_schema') != METRICS_SCHEMA:
        raise ValueError(f'unsupported metrics_schema: {plan.get("metrics_schema")!r}')
    schedule = plan.get('schedule')
    if not isinstance(schedule, list) or not schedule:
        raise ValueError('plan schedule must be a non-empty list')
    seen_keys: set[tuple[str, str, int]] = set()
    for expected_idx, slot in enumerate(schedule):
        if not isinstance(slot, dict):
            raise ValueError(f'invalid slot at index {expected_idx}')
        if slot.get('slot_index') != expected_idx:
            raise ValueError(f'slot_index mismatch at {expected_idx}: got {slot.get("slot_index")!r}')
        key = (slot.get('task'), slot.get('arm'), slot.get('repetition'))
        if not isinstance(key[0], str) or not isinstance(key[1], str) or type(key[2]) is not int or key[2] < 1:
            raise ValueError(f'malformed slot entry at {expected_idx}: {slot!r}')
        if key in seen_keys:
            raise ValueError(f'duplicate slot in schedule: {key!r}')
        seen_keys.add(key)
    recalculated = compute_plan_hash(plan)
    stored = plan.get('plan_hash')
    if not isinstance(stored, str) or stored != recalculated:
        raise ValueError(f'plan_hash mismatch: stored={stored!r} recalculated={recalculated!r}')
    return plan


def validate_header(header: dict[str, Any], expected_plan: dict[str, Any]) -> dict[str, Any]:
    """Validate an experiment JSONL header against an expected plan, always recalculating hash."""
    if not isinstance(header, dict) or header.get('type') != 'experiment':
        raise ValueError('missing or invalid experiment header')
    recalculated = compute_plan_hash(header)
    stored = header.get('plan_hash')
    expected_hash = compute_plan_hash(expected_plan)
    if stored is not None and stored != recalculated:
        raise ValueError(f'header plan_hash tampered or stale: stored={stored!r} recalculated={recalculated!r}')
    if recalculated != expected_hash:
        raise ValueError(f'header plan_hash mismatch: got={recalculated!r} expected={expected_hash!r}')
    return header


def schedule_lookup(plan: dict[str, Any]) -> dict[tuple[str, str, int], int]:
    """Return mapping (task, arm, repetition) -> slot_index."""
    return {
        (slot['task'], slot['arm'], slot['repetition']): slot['slot_index']
        for slot in plan['schedule']
    }


def validate_slot(row: dict[str, Any], plan: dict[str, Any]) -> tuple[int, tuple[str, str, int]]:
    """Verify a trial row belongs to the plan schedule and its slot_index matches."""
    if not isinstance(row, dict):
        raise ValueError('trial row must be a JSON object')
    key = (row.get('task'), row.get('arm'), row.get('repetition'))
    lookup = schedule_lookup(plan)
    if key not in lookup:
        raise ValueError(f'out-of-plan slot: {key!r}')
    expected_index = lookup[key]
    if 'slot_index' in row and row['slot_index'] is not None:
        if type(row['slot_index']) is not int or row['slot_index'] != expected_index:
            raise ValueError(
                f'slot_index mismatch for {key!r}: row has {row["slot_index"]!r}, expected {expected_index}'
            )
    return expected_index, key


def parse_slot_indices(spec: str, total_slots: int) -> list[int]:
    """Parse slot selector like '3', '0,2,5', or '2-4' into sorted unique indices."""
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError('empty slot index specification')
    indices: set[int] = set()
    for part in spec.split(','):
        token = part.strip()
        if not token:
            raise ValueError(f'empty token in slot selector: {spec!r}')
        if '-' in token:
            pieces = token.split('-')
            if len(pieces) != 2 or not pieces[0].isdigit() or not pieces[1].isdigit():
                raise ValueError(f'invalid slot range: {token!r}')
            lo, hi = int(pieces[0]), int(pieces[1])
            if lo > hi:
                raise ValueError(f'inverted slot range: {token!r}')
            for idx in range(lo, hi + 1):
                indices.add(idx)
        else:
            if not token.isdigit():
                raise ValueError(f'invalid slot index: {token!r}')
            indices.add(int(token))
    ordered = sorted(indices)
    for idx in ordered:
        if idx < 0 or idx >= total_slots:
            raise ValueError(f'slot index {idx} out of bounds for schedule of length {total_slots}')
    return ordered


def expected_submission_filename(task_id: str, repetition: int, arm: str) -> str:
    return f'{task_id}-{repetition}-{arm}.tar'


def validate_submission_file(
    row: dict[str, Any],
    submission_dir: Path,
) -> Path:
    """Strictly validate submission filename (no traversal/symlink) and SHA-256."""
    sub_name = row.get('submission')
    sub_sha = row.get('submission_sha256')
    expected_name = expected_submission_filename(row['task'], row['repetition'], row['arm'])
    if not isinstance(sub_name, str) or sub_name != expected_name or not SAFE_SUBMISSION_RE.match(sub_name):
        raise ValueError(f'invalid submission filename {sub_name!r}, expected {expected_name!r}')
    if '/' in sub_name or '\\' in sub_name or '..' in sub_name:
        raise ValueError(f'path traversal in submission filename: {sub_name!r}')
    if not isinstance(sub_sha, str) or len(sub_sha) != 64:
        raise ValueError(f'missing or invalid submission_sha256 for {sub_name!r}')
    root = submission_dir.resolve()
    candidate = submission_dir / sub_name
    if candidate.is_symlink():
        raise ValueError(f'submission is a symlink: {candidate}')
    if not candidate.is_file():
        raise ValueError(f'submission file missing: {candidate}')
    if candidate.resolve().parent != root:
        raise ValueError(f'submission escapes submission_dir: {candidate}')
    actual_sha = sha256_file(candidate)
    if actual_sha != sub_sha:
        raise ValueError(f'submission SHA-256 mismatch for {sub_name}: expected {sub_sha}, got {actual_sha}')
    return candidate


def write_plan(plan: dict[str, Any], path: Path) -> None:
    validate_plan(plan)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical_json(plan) + '\n', encoding='utf-8')


def load_plan(path: Path) -> dict[str, Any]:
    raw = json.loads(Path(path).read_text(encoding='utf-8'))
    return validate_plan(raw)
