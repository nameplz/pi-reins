#!/usr/bin/env python3
"""Canonical experiment plan generation, hashing, role-bundle verification, and slot validation (v3)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import platform
import re
import sys
from typing import Any

PLAN_SCHEMA = 1
METRICS_SCHEMA = 3
MAX_SUBMISSION_BYTES = 80 * 1024 * 1024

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
    'local_grade.py',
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
    'grade_mode',
    'repeats',
    'seconds_per_invocation',
    'trial_seconds',
    'retry_policy',
    'arms',
    'force_compact',
    'task_ids',
    'task_fingerprints',
    'fixtures_sha256',
    'private_manifest_sha256',
    'template_sha256',
    'candidate_sha256',
    'scope_policy_sha256',
    'runner_bundle_sha256',
    'grader_sha256',
    'environment',
    'schedule',
)

LEGACY_V2_PLAN_HASH_KEYS = (
    'pi', 'codex', 'model', 'thinking', 'suite', 'split', 'repeats',
    'seconds_per_run', 'arms', 'task_ids', 'fixtures_sha256', 'force_compact',
)

SAFE_SUBMISSION_RE = re.compile(r'^[A-Za-z0-9._-]+-\d+-[A-Za-z0-9._-]+\.tar$')
HEX64_RE = re.compile(r'^[0-9a-f]{64}$')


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


def default_environment(
    *,
    runner_image_digest: str | None = None,
    grader_image_digest: str | None = None,
) -> dict[str, Any]:
    return {
        'python_version': platform.python_version(),
        'platform': sys.platform,
        'runner_image_digest': runner_image_digest,
        'grader_image_digest': grader_image_digest,
    }


def compute_bundle_sha256(
    eval_dir: Path,
    filenames: tuple[str, ...],
    *,
    strict: bool = True,
) -> dict[str, str]:
    bundle: dict[str, str] = {}
    missing: list[str] = []
    for name in sorted(filenames):
        target = eval_dir / name
        if target.is_file() and not target.is_symlink():
            bundle[name] = sha256_file(target)
        else:
            missing.append(name)
    if strict and missing:
        raise ValueError(f'missing required bundle files in {eval_dir}: {missing}')
    return bundle


def compute_runner_bundle_sha256(eval_dir: Path, *, strict: bool = True) -> dict[str, str]:
    return compute_bundle_sha256(eval_dir, RUNNER_BUNDLE_FILES, strict=strict)


def compute_grader_bundle_sha256(eval_dir: Path, *, strict: bool = True) -> dict[str, str]:
    return compute_bundle_sha256(eval_dir, GRADER_BUNDLE_FILES, strict=strict)


def verify_role_bundle(plan: dict[str, Any], eval_dir: Path, *, role: str) -> None:
    """Verify the active environment's required bundle matches the canonical plan exactly."""
    if role == 'runner':
        expected = plan.get('runner_bundle_sha256')
        actual = compute_runner_bundle_sha256(eval_dir, strict=True)
        if not isinstance(expected, dict) or actual != expected:
            raise ValueError('runner_bundle_sha256 mismatch against canonical plan')
    elif role == 'grader':
        expected = plan.get('grader_sha256')
        actual = compute_grader_bundle_sha256(eval_dir, strict=True)
        if not isinstance(expected, dict) or actual != expected:
            raise ValueError('grader_sha256 mismatch against canonical plan')
    else:
        raise ValueError(f'unknown role: {role!r}')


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
    if type(repeats) is not int or not 1 <= repeats <= 5:
        raise ValueError(f'invalid repeats: {repeats!r}')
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
    grade_mode: str | None = None,
    private_manifest_sha256: str | None = None,
    grader_sha256: dict[str, str] | None = None,
    environment: dict[str, Any] | None = None,
    stock_only: bool = False,
    candidate: str = 'prompt',
) -> dict[str, Any]:
    """Create a complete canonical v3 experiment plan."""
    if grade_mode is None:
        if suite in ('swebench', 'tbench'):
            grade_mode = 'separate'
        elif suite in ('medium-dev', 'resume-after-edit'):
            grade_mode = 'external_local'
        else:
            grade_mode = 'inline'
    if grade_mode not in ('inline', 'separate', 'external_local'):
        raise ValueError(f'invalid grade_mode: {grade_mode!r}')

    schedule = build_schedule(tasks, repeats, stock_only=stock_only, candidate=candidate)
    runner_bundle = compute_runner_bundle_sha256(eval_dir, strict=True)
    if grader_sha256 is not None:
        grader_bundle = dict(grader_sha256)
    else:
        grader_bundle = compute_grader_bundle_sha256(eval_dir, strict=True)

    env_meta = environment if (isinstance(environment, dict) and environment) else default_environment()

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
        'grade_mode': grade_mode,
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
        'private_manifest_sha256': private_manifest_sha256,
        'template_sha256': template_sha256,
        'candidate_sha256': candidate_sha256,
        'scope_policy_sha256': scope_policy_sha256,
        'runner_bundle_sha256': runner_bundle,
        'grader_sha256': grader_bundle,
        'environment': env_meta,
        'schedule': schedule,
        'planned_runs': len(schedule),
    }
    plan_obj['plan_hash'] = compute_plan_hash(plan_obj)
    return plan_obj


def validate_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Strictly validate plan types, digests, counts, canonical schedule, and recalculated plan_hash."""
    if not isinstance(plan, dict):
        raise ValueError('plan must be a JSON object')
    if plan.get('plan_schema') != PLAN_SCHEMA:
        raise ValueError(f'unsupported plan_schema: {plan.get("plan_schema")!r}')
    if plan.get('metrics_schema') != METRICS_SCHEMA:
        raise ValueError(f'unsupported metrics_schema: {plan.get("metrics_schema")!r}')
    if plan.get('grade_mode') not in ('inline', 'separate', 'external_local'):
        raise ValueError(f'invalid or missing grade_mode: {plan.get("grade_mode")!r}')

    repeats = plan.get('repeats')
    if type(repeats) is not int or not 1 <= repeats <= 5:
        raise ValueError(f'invalid repeats: {repeats!r}')

    task_ids = plan.get('task_ids')
    if not isinstance(task_ids, list) or not task_ids or any(not isinstance(t, str) or not t for t in task_ids):
        raise ValueError('plan task_ids must be a non-empty list of strings')
    if len(set(task_ids)) != len(task_ids):
        raise ValueError('duplicate task_ids in plan')

    arms = plan.get('arms')
    if not isinstance(arms, list) or not arms or len(arms) > 2 or any(not isinstance(a, str) or not a for a in arms):
        raise ValueError(f'invalid arms: {arms!r}')
    if len(set(arms)) != len(arms):
        raise ValueError('duplicate arms in plan')

    for digest_key in ('fixtures_sha256', 'template_sha256', 'scope_policy_sha256'):
        val = plan.get(digest_key)
        if not isinstance(val, str) or not HEX64_RE.match(val):
            raise ValueError(f'missing or invalid {digest_key}: {val!r}')
    priv_sha = plan.get('private_manifest_sha256')
    if priv_sha is not None and (not isinstance(priv_sha, str) or not HEX64_RE.match(priv_sha)):
        raise ValueError(f'invalid private_manifest_sha256: {priv_sha!r}')

    runner_bundle = plan.get('runner_bundle_sha256')
    if not isinstance(runner_bundle, dict) or set(runner_bundle) != set(RUNNER_BUNDLE_FILES):
        raise ValueError('runner_bundle_sha256 must contain exact digests for all required runner files')
    if any(not isinstance(v, str) or not HEX64_RE.match(v) for v in runner_bundle.values()):
        raise ValueError('invalid digest in runner_bundle_sha256')

    grader_bundle = plan.get('grader_sha256')
    if not isinstance(grader_bundle, dict) or set(grader_bundle) != set(GRADER_BUNDLE_FILES):
        raise ValueError('grader_sha256 must contain exact digests for all required grader files')
    if any(not isinstance(v, str) or not HEX64_RE.match(v) for v in grader_bundle.values()):
        raise ValueError('invalid digest in grader_sha256')

    env_meta = plan.get('environment')
    if not isinstance(env_meta, dict) or not env_meta:
        raise ValueError('plan environment metadata must be a non-empty object')

    schedule = plan.get('schedule')
    if not isinstance(schedule, list) or not schedule:
        raise ValueError('plan schedule must be a non-empty list')

    planned_runs = plan.get('planned_runs')
    if type(planned_runs) is not int or planned_runs != len(schedule):
        raise ValueError(f'planned_runs ({planned_runs!r}) must equal len(schedule) ({len(schedule)})')

    stock_only = arms == ['stock']
    candidate = arms[1] if len(arms) == 2 else 'stock'
    expected_schedule = build_schedule(
        [{'id': tid} for tid in task_ids],
        repeats,
        stock_only=stock_only,
        candidate=candidate,
    )
    if len(schedule) != len(expected_schedule):
        raise ValueError(f'schedule length {len(schedule)} does not match expected {len(expected_schedule)}')

    seen_keys: set[tuple[str, str, int]] = set()
    for expected_idx, (slot, exp_slot) in enumerate(zip(schedule, expected_schedule)):
        if not isinstance(slot, dict):
            raise ValueError(f'invalid slot at index {expected_idx}')
        if type(slot.get('slot_index')) is not int or slot['slot_index'] != expected_idx:
            raise ValueError(f'slot_index mismatch at {expected_idx}: got {slot.get("slot_index")!r}')
        rep_val = slot.get('repetition')
        if type(rep_val) is not int or not 1 <= rep_val <= repeats:
            raise ValueError(f'invalid repetition at {expected_idx}: {rep_val!r}')
        key = (slot.get('task'), slot.get('arm'), rep_val)
        if key != (exp_slot['task'], exp_slot['arm'], exp_slot['repetition']):
            raise ValueError(f'non-canonical schedule entry at {expected_idx}: got {key!r}, expected {exp_slot!r}')
        if key in seen_keys:
            raise ValueError(f'duplicate slot in schedule: {key!r}')
        seen_keys.add(key)

    stored = plan.get('plan_hash')
    recalculated = compute_plan_hash(plan)
    if not isinstance(stored, str) or not HEX64_RE.match(stored) or stored != recalculated:
        raise ValueError(f'plan_hash mismatch: stored={stored!r} recalculated={recalculated!r}')
    return plan


def validate_header(header: dict[str, Any], expected_plan: dict[str, Any]) -> dict[str, Any]:
    """Validate an experiment JSONL header against an expected plan, always requiring & recalculating plan_hash."""
    if not isinstance(header, dict) or header.get('type') != 'experiment':
        raise ValueError('missing or invalid experiment header')
    validate_plan(expected_plan)
    stored = header.get('plan_hash')
    if not isinstance(stored, str) or not HEX64_RE.match(stored):
        raise ValueError('experiment header missing valid plan_hash')
    recalculated = compute_plan_hash(header)
    expected_hash = expected_plan['plan_hash']
    if stored != recalculated:
        raise ValueError(f'header plan_hash tampered or stale: stored={stored!r} recalculated={recalculated!r}')
    if recalculated != expected_hash:
        raise ValueError(f'header plan_hash mismatch: got={recalculated!r} expected={expected_hash!r}')
    if 'planned_runs' in header and (type(header['planned_runs']) is not int or header['planned_runs'] != len(expected_plan['schedule'])):
        raise ValueError(f'header planned_runs mismatch: {header.get("planned_runs")!r}')
    if 'executed_slots' in header and header['executed_slots'] is not None:
        es = header['executed_slots']
        total = len(expected_plan['schedule'])
        if (not isinstance(es, list) or not es
                or any(type(i) is not int or not 0 <= i < total for i in es)
                or len(set(es)) != len(es) or es != sorted(es)):
            raise ValueError(f'invalid executed_slots in header: {es!r}')
    return header


def schedule_lookup(plan: dict[str, Any]) -> dict[tuple[str, str, int], int]:
    """Return mapping (task, arm, repetition) -> slot_index."""
    return {
        (slot['task'], slot['arm'], slot['repetition']): slot['slot_index']
        for slot in plan['schedule']
    }


def validate_slot(
    row: dict[str, Any],
    plan: dict[str, Any],
    *,
    executed_slots: set[int] | None = None,
    require_slot_index: bool = True,
) -> tuple[int, tuple[str, str, int]]:
    """Verify a trial row belongs to the plan schedule, has valid int types, and matches slot_index & shard assignment."""
    if not isinstance(row, dict):
        raise ValueError('trial row must be a JSON object')
    task = row.get('task')
    arm = row.get('arm')
    rep = row.get('repetition')
    if not isinstance(task, str) or not isinstance(arm, str) or type(rep) is not int:
        raise ValueError(f'invalid row key types: task={task!r}, arm={arm!r}, repetition={rep!r}')
    key = (task, arm, rep)
    lookup = schedule_lookup(plan)
    if key not in lookup:
        raise ValueError(f'out-of-plan slot: {key!r}')
    expected_index = lookup[key]
    slot_index = row.get('slot_index')
    if require_slot_index:
        if type(slot_index) is not int:
            raise ValueError(f'missing or non-int slot_index for {key!r}: {slot_index!r}')
        if slot_index != expected_index:
            raise ValueError(
                f'slot_index mismatch for {key!r}: row has {slot_index!r}, expected {expected_index}'
            )
    elif slot_index is not None:
        if type(slot_index) is not int or slot_index != expected_index:
            raise ValueError(
                f'slot_index mismatch for {key!r}: row has {slot_index!r}, expected {expected_index}'
            )
    if executed_slots is not None and expected_index not in executed_slots:
        raise ValueError(
            f'slot_index {expected_index} ({key!r}) not in shard executed_slots {sorted(executed_slots)!r}'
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
    *,
    max_bytes: int = MAX_SUBMISSION_BYTES,
) -> Path:
    """Strictly validate submission dir (non-symlink), filename (no traversal/symlink), size, and SHA-256."""
    sub_dir = Path(submission_dir)
    if sub_dir.is_symlink() or not sub_dir.is_dir():
        raise ValueError(f'submission_dir is missing or a symlink: {sub_dir}')
    sub_name = row.get('submission')
    sub_sha = row.get('submission_sha256')
    if type(row.get('repetition')) is not int:
        raise ValueError(f'invalid repetition in row: {row.get("repetition")!r}')
    expected_name = expected_submission_filename(row['task'], row['repetition'], row['arm'])
    if not isinstance(sub_name, str) or sub_name != expected_name or not SAFE_SUBMISSION_RE.match(sub_name):
        raise ValueError(f'invalid submission filename {sub_name!r}, expected {expected_name!r}')
    if '/' in sub_name or '\\' in sub_name or '..' in sub_name:
        raise ValueError(f'path traversal in submission filename: {sub_name!r}')
    if not isinstance(sub_sha, str) or not HEX64_RE.match(sub_sha):
        raise ValueError(f'missing or invalid submission_sha256 for {sub_name!r}')
    root = sub_dir.resolve()
    candidate = sub_dir / sub_name
    if candidate.is_symlink():
        raise ValueError(f'submission is a symlink: {candidate}')
    if not candidate.is_file():
        raise ValueError(f'submission file missing: {candidate}')
    if candidate.resolve().parent != root:
        raise ValueError(f'submission escapes submission_dir: {candidate}')
    size = candidate.stat().st_size
    if size <= 0 or size > max_bytes:
        raise ValueError(f'submission size {size} out of bounds (1..{max_bytes}): {sub_name}')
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
