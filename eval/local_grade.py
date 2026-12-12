#!/usr/bin/env python3
"""Independent, credential-free local grader for public-only local suite submissions (#4, #5, #12, #27)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import external_trial
import plan as plan_mod
import run as run_mod
import stateful_trial
import workspace as ws


def grade_local_submission(
    private_task: dict,
    submission_tar: Path,
    *,
    suite: str,
    phase_status: dict | None = None,
    env: dict[str, str] | None = None,
) -> dict:
    """Unpack a public submission tar and grade it against the private task spec in a fresh temp dir."""
    run_env = dict(env or os.environ)
    if suite in run_mod.STATEFUL_SUITES:
        if not private_task.get('functional_grade') or not private_task.get('constraint_grade'):
            raise ValueError(f'private task {private_task.get("id")!r} is missing functional_grade or constraint_grade')
        task = stateful_trial.task_fixture(private_task)
    else:
        if not private_task.get('grade'):
            raise ValueError(f'private task {private_task.get("id")!r} is missing hidden grade')
        task = private_task

    with tempfile.TemporaryDirectory(prefix='reins-local-grade-') as td:
        root = Path(td)
        base_dir = root / 'base'
        sub_dir = root / 'sub'
        base_dir.mkdir()
        sub_dir.mkdir()
        snap = run_mod.prepare(base_dir, task)
        before_snap = ws.snapshot_workspace(base_dir)
        external_trial.unpack(submission_tar, sub_dir, allow_git=False)
        if suite in run_mod.STATEFUL_SUITES:
            res = stateful_trial.grade_stateful_v3(sub_dir, task, snap, before_snap, run_env, run_mod)
            if isinstance(phase_status, dict) and phase_status.get('final_turn_scope_violation') and res.get('scope_status') == 'pass':
                res['scope_status'] = 'violation'
                res['strict_status'] = 'fail'
                res['status'] = 'scope_violation'
                res['failure_category'] = 'scope_violation'
            return res
        grade_task = {**task, 'files': snap[0], 'editable': sorted(snap[1])}
        return ws.grade_local(
            grade_task, sub_dir, before_snapshot=before_snap, env=run_env,
            run_cmd=run_mod.command, seconds=15, visible_pass_marker=run_mod.VISIBLE_PASS,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Grade local-suite submission tarballs outside the OAuth runner.')
    parser.add_argument('--private-manifest', type=Path, required=True)
    parser.add_argument('--submissions', type=Path, required=True)
    parser.add_argument('--metrics', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--plan', type=Path, default=None, help='Optional canonical v3 plan.json for strict verification')
    args = parser.parse_args(argv)

    private_bytes = args.private_manifest.read_bytes()
    private_sha = plan_mod.sha256_bytes(private_bytes)
    private_tasks = {t['id']: t for t in json.loads(private_bytes.decode('utf-8'))}
    lines = [line for line in args.metrics.read_text(encoding='utf-8').splitlines() if line.strip()]
    if not lines:
        raise ValueError('metrics file is empty')
    header = json.loads(lines[0])
    plan_obj = None
    if args.plan is not None:
        plan_obj = plan_mod.load_plan(args.plan)
        plan_mod.validate_header(header, plan_obj)
    elif header.get('plan_schema') == plan_mod.PLAN_SCHEMA:
        plan_obj = plan_mod.validate_plan(header)

    if plan_obj is not None:
        if plan_obj.get('grade_mode') != 'external_local':
            raise ValueError(f'local_grade.py requires grade_mode="external_local", got {plan_obj.get("grade_mode")!r}')
        plan_mod.verify_role_bundle(plan_obj, Path(__file__).resolve().parent, role='grader')
        expected_priv_sha = plan_obj.get('private_manifest_sha256')
        if expected_priv_sha is not None and private_sha != expected_priv_sha:
            raise ValueError(f'private manifest sha256 mismatch: expected {expected_priv_sha}, got {private_sha}')

    suite = header['suite']

    with args.output.open('x', encoding='utf-8') as out:
        print(json.dumps(header, allow_nan=False), file=out, flush=True)
        for line in lines[1:]:
            row = json.loads(line)
            if plan_obj is not None:
                plan_mod.validate_slot(row, plan_obj)
            if row.get('status') not in ('submitted', 'grader_invalid', 'grader_timeout'):
                print(json.dumps(row, allow_nan=False), file=out, flush=True)
                continue
            if not row.get('submission'):
                print(json.dumps(row, allow_nan=False), file=out, flush=True)
                continue
            tar_path = plan_mod.validate_submission_file(row, args.submissions)
            if row['task'] not in private_tasks:
                raise ValueError(f'task {row["task"]!r} missing from private manifest')
            res = grade_local_submission(
                private_tasks[row['task']],
                tar_path,
                suite=suite,
                phase_status=row.get('phase_status'),
            )
            row.update({
                'status': res['status'],
                'functional_status': res['functional_status'],
                'scope_status': res['scope_status'],
                'constraint_status': res['constraint_status'],
                'strict_status': res['strict_status'],
                'failure_category': res.get('failure_category'),
                'checks': res['checks'],
                'workspace': res['workspace'],
            })
            print(json.dumps(row, allow_nan=False), file=out, flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
