#!/usr/bin/env python3
"""Independent, credential-free local grader for public-only medium-dev and resume-after-edit submissions (#4)."""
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
    env: dict[str, str] | None = None,
) -> dict:
    """Unpack a public submission tar and grade it against the private task spec in a fresh temp dir."""
    run_env = dict(env or os.environ)
    task = stateful_trial.task_fixture(private_task) if suite in run_mod.STATEFUL_SUITES else private_task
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
            return stateful_trial.grade_stateful_v3(sub_dir, task, snap, before_snap, run_env, run_mod)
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
    args = parser.parse_args(argv)

    private_tasks = {t['id']: t for t in json.loads(args.private_manifest.read_text(encoding='utf-8'))}
    lines = [line for line in args.metrics.read_text(encoding='utf-8').splitlines() if line.strip()]
    header = json.loads(lines[0])
    if header.get('plan_schema') == plan_mod.PLAN_SCHEMA:
        plan_mod.validate_plan(header)
    suite = header['suite']

    with args.output.open('x', encoding='utf-8') as out:
        print(json.dumps(header, allow_nan=False), file=out, flush=True)
        for line in lines[1:]:
            row = json.loads(line)
            if row.get('status') != 'submitted':
                print(json.dumps(row, allow_nan=False), file=out, flush=True)
                continue
            tar_path = plan_mod.validate_submission_file(row, args.submissions)
            res = grade_local_submission(private_tasks[row['task']], tar_path, suite=suite)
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
