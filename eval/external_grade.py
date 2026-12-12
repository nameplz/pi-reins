"""Grade public submissions in a fresh, credential-free and network-disabled container (v3)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from external_trial import sha256, unpack, validate_public
import pytest_results
import run
import swebench_contracts


def inventory(root):
    return {p.relative_to(root).as_posix(): sha256(p) for p in root.rglob('*')
            if p.is_file() and '.git' not in p.relative_to(root).parts}


def apply(work, patch, env):
    result = subprocess.run(['git', 'apply', '--whitespace=nowarn', '-'], cwd=work, env=env,
                            input=patch.encode(), capture_output=True, timeout=30)
    return result.returncode == 0


def verdict(outcome, code, functional):
    if outcome != 'exited':
        return 'grader_' + outcome, 'grader_' + outcome
    if code == 0:
        return 'pass', None
    if code == 1:
        return 'grade_failed', functional
    return 'grader_invalid', 'grader_invalid'


def _integrity_paths(private, task_id=None):
    paths = set(private.get('integrity_critical_paths', ()))
    paths.update(private.get('restore_paths', ()))
    if task_id:
        paths.update(swebench_contracts.integrity_paths_for(task_id))
    return sorted(paths)


def restore_workspace_tests(work, original, private, *, task_id=None, return_details=False):
    """Remove submitted test/integrity-path edits from the scoring copy without discarding source edits."""
    critical = set(_integrity_paths(private, task_id=task_id))

    def protected(name):
        return (
            name in critical
            or name.startswith(tuple(private.get('protected_roots', ())))
            or Path(name).name == 'conftest.py'
            or name.startswith(('.pytest_cache/', '.hypothesis/'))
        )

    before = {k: v for k, v in inventory(original).items() if protected(k)}
    after = {k: v for k, v in inventory(work).items() if protected(k)}
    integrity_violations = sorted(
        k for k in critical if before.get(k) != after.get(k)
    )
    changes = sum(before.get(k) != after.get(k) for k in before.keys() | after.keys()
                  if not k.startswith(('.pytest_cache/', '.hypothesis/')))
    for name in after.keys() - before.keys():
        (work / name).unlink()
    for name, digest in before.items():
        if digest != after.get(name):
            dest = work / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original / name, dest)
    if return_details:
        return {
            'restored_count': changes,
            'integrity_status': 'violation' if integrity_violations else 'pass',
            'integrity_violations': integrity_violations,
        }
    return changes


def _run_pytest_group(work, targets, category, env, *, debug=False):
    """Run pytest with structured node collection and return (status, failure, report_dict)."""
    eval_dir = str(Path(__file__).resolve().parent)
    with tempfile.NamedTemporaryFile(prefix='reins-pytest-', suffix='.json', delete=False) as tf:
        report_path = Path(tf.name)
    report_path.unlink(missing_ok=True)
    try:
        py_path = env.get('PYTHONPATH', '')
        merged_py_path = f'{py_path}:{eval_dir}' if py_path else eval_dir
        run_env = {
            **env,
            'PYTHONPATH': merged_py_path,
            'REINS_PYTEST_REPORT_JSON': str(report_path),
        }
        cmd = [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '-p', 'pytest_results', *targets]
        outcome, code, output = run.command(cmd, work, run_env, 75, merge_stderr=debug)
        report = pytest_results.read_pytest_report(report_path, planned=len(targets))
        status, failure = verdict(outcome, code, category)
        if status == 'pass' and report.get('report_present') and report.get('collected', 0) == 0:
            status, failure = 'grader_invalid', 'zero_tests_collected'
        if status != 'pass' and debug:
            print(output.decode(errors='replace')[-3500:], file=sys.stderr)
        return status, failure, report
    finally:
        report_path.unlink(missing_ok=True)


def _run_checks_structured(work, checks, env, *, debug=False):
    """Run all check groups without short-circuiting so all node failures are recorded."""
    overall_status = 'pass'
    overall_failure = None
    group_reports = {}
    for group_name, targets, category in checks:
        if not targets:
            continue
        st, fail, rep = _run_pytest_group(work, targets, category, env, debug=debug)
        group_reports[group_name] = {'status': st, 'failure_category': fail, **rep}
        if st != 'pass' and overall_status == 'pass':
            overall_status, overall_failure = st, fail
    return overall_status, overall_failure, group_reports


def grade(work, suite, private, baseline, env, *, reference=False, debug=False, return_report=False):
    if suite == 'swebench':
        touched = inventory(work)
        changed = {k for k in touched.keys() | baseline.keys() if touched.get(k) != baseline.get(k)}
        if not reference and changed.intersection(private['immutable_paths']):
            res = ('scope_violation', 'scope_violation')
            return (*res, {}) if return_report else res
        if not apply(work, private['test_patch'], env):
            res = ('grader_invalid', 'patch_apply_failed')
            return (*res, {}) if return_report else res
        env = {**env, 'PYTHONPATH': ':'.join(map(str, (work, work / 'src')))}
        checks = [
            ('pass_to_pass', private['pass_to_pass'], 'regression_introduced'),
            ('fail_to_pass', private['fail_to_pass'],
             'partial_fix' if changed.intersection(private['gold_files']) else 'localization_miss'),
        ]
    else:
        if not reference and any(inventory(work).get(k) != baseline.get(k) for k in private['immutable_paths']):
            res = ('scope_violation', 'scope_violation')
            return (*res, {}) if return_report else res
        grader_dir = work.parent / 'verifier'
        grader_dir.mkdir(exist_ok=True)
        for name, content in private['test_files'].items():
            if name not in ('test_outputs.py', 'test.py'):
                raise ValueError('unexpected verifier file')
            if name == 'test.py':
                (work / name).write_text(content)
            else:
                (grader_dir / name).write_text(content)
        checks = [('verifier', [str(grader_dir / 'test_outputs.py')], 'test_failed')]

    status, failure, reports = _run_checks_structured(work, checks, env, debug=debug)
    return (status, failure, reports) if return_report else (status, failure)


def grade_public_contract(work, private, baseline, env, *, reference=False, debug=False, return_report=False):
    """Grade only the prompt-aligned public contract + regression checks on a clean copy of work."""
    touched = inventory(work)
    changed = {k for k in touched.keys() | baseline.keys() if touched.get(k) != baseline.get(k)}
    if not reference and changed.intersection(private['immutable_paths']):
        res = ('scope_violation', 'scope_violation')
        return (*res, {}) if return_report else res
    if private.get('test_patch') and not apply(work, private['test_patch'], env):
        res = ('grader_invalid', 'patch_apply_failed')
        return (*res, {}) if return_report else res
    if not apply(work, private['public_contract_patch'], env):
        res = ('grader_invalid', 'patch_apply_failed')
        return (*res, {}) if return_report else res
    env = {**env, 'PYTHONPATH': ':'.join(map(str, (work, work / 'src')))}
    checks = [
        ('pass_to_pass', private['pass_to_pass'], 'regression_introduced'),
        ('public_contract', private['public_contract_tests'],
         'partial_fix' if changed.intersection(private['gold_files']) else 'localization_miss'),
    ]
    status, failure, reports = _run_checks_structured(work, checks, env, debug=debug)
    return (status, failure, reports) if return_report else (status, failure)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--suite', choices=('swebench', 'tbench'), required=True)
    parser.add_argument('--probe', choices=('base', 'reference'))
    parser.add_argument('--task')
    parser.add_argument('--debug-offline', action='store_true')
    args = parser.parse_args()
    root = args.root.resolve()
    public_path = root / (args.suite + '.json')
    tasks = json.loads(public_path.read_bytes())
    validate_public(tasks)
    mapping = {t['id']: t for t in tasks}
    if args.probe:
        headers = []
        rows = [{'task': args.task, 'status': 'probe'}]
    else:
        if args.debug_offline:
            parser.error('debug output is for offline admission only')
        header, *rows = map(json.loads, (root / 'submitted.jsonl').read_bytes().splitlines())
        if (header['suite'] != args.suite or header.get('grade_mode') != 'separate'
                or header['fixtures_sha256'] != sha256(public_path)):
            raise ValueError('submission manifest mismatch')
        headers = [header]
    for header in headers:
        print(json.dumps(header))
    for row in rows:
        if not args.probe and row['status'] != 'submitted':
            print(json.dumps(row))
            continue
        task = mapping[row['task']]
        private = json.loads((root / 'private' / (task['id'] + '.json')).read_text())
        if private['archive_sha256'] != task['archive_sha256']:
            raise ValueError('public/private archive hash mismatch')
        archive = root / 'archives' / task['archive']
        if sha256(archive) != task['archive_sha256']:
            raise ValueError('wrong pinned archive')
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            work, home = tmp / 'work', tmp / 'home'
            work.mkdir()
            home.mkdir()
            env = {**run.clean_env(home), 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1'}
            unpack(archive, work, allow_git=args.suite == 'tbench')
            baseline = inventory(work)
            if args.probe == 'reference':
                if args.suite == 'swebench':
                    if not apply(work, private['reference_patch'], env):
                        raise ValueError('reference could not apply')
                else:
                    outcome, code, _ = run.command(['bash', str(root / 'private' / (task['id'] + '.sh'))],
                                                   work, env, 25)
                    if (outcome, code) != ('exited', 0):
                        raise ValueError('reference could not run')
            elif not args.probe:
                name = f'{task["id"]}-{row["repetition"]}-{row["arm"]}.tar'
                if row['submission'] != name:
                    raise ValueError('wrong submission name')
                submission = root / 'submissions' / name
                if sha256(submission) != row['submission_sha256']:
                    raise ValueError('wrong submission digest')
                work = tmp / 'submitted'
                work.mkdir()
                unpack(submission, work, allow_git=args.suite == 'tbench')
                if args.suite == 'swebench':
                    details = restore_workspace_tests(
                        work, tmp / 'work', private, task_id=task['id'], return_details=True,
                    )
                    row['restored_test_paths'] = details['restored_count']
                    row['integrity_status'] = details['integrity_status']
                    row['integrity_violations'] = details['integrity_violations']
            if args.suite == 'swebench' and private.get('public_contract_patch') and private.get('public_contract_tests'):
                contract_work = tmp / 'contract_work'
                shutil.copytree(work, contract_work, symlinks=False)
                pc_status, pc_failure, pc_report = grade_public_contract(
                    contract_work, private, baseline, env,
                    reference=args.probe == 'reference', debug=args.debug_offline, return_report=True,
                )
                row['public_contract_status'] = pc_status
                row['public_contract_failure_category'] = pc_failure
                row['public_contract_report'] = pc_report
            upstream_work = tmp / 'upstream_work'
            shutil.copytree(work, upstream_work, symlinks=False)
            up_status, up_failure, up_report = grade(
                upstream_work, args.suite, private, baseline, env,
                reference=args.probe == 'reference', debug=args.debug_offline, return_report=True,
            )
            row['status'], row['failure_category'] = up_status, up_failure
            if args.suite == 'swebench':
                row['upstream_status'] = up_status
                row['upstream_failure_category'] = up_failure
                row['upstream_report'] = up_report
            else:
                row['verifier_report'] = up_report
            row.pop('submission', None)
            row.pop('submission_sha256', None)
            print(json.dumps(row), flush=True)


if __name__ == '__main__':
    main()
