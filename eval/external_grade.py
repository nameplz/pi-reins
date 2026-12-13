"""Grade public submissions in a fresh, credential-free and network-disabled container (v3)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from external_trial import sha256, unpack, validate_public
import plan as plan_mod
import pytest_results
import run
import swebench_contracts


def inventory(root):
    return {p.relative_to(root).as_posix(): sha256(p) for p in root.rglob('*')
            if p.is_file() and not p.is_symlink() and '.git' not in p.relative_to(root).parts}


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


def _remove_any(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


def restore_workspace_tests(work, original, private, *, task_id=None, return_details=False):
    """Remove submitted test/integrity-path edits (including dir/symlink replacements) without losing source edits."""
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

    # Detect tampering on critical paths even if replaced by a directory or symlink (#23)
    integrity_violations = []
    for k in sorted(critical):
        target = work / k
        if target.is_symlink() or target.is_dir() or before.get(k) != after.get(k):
            integrity_violations.append(k)

    changes = sum(before.get(k) != after.get(k) for k in before.keys() | after.keys()
                  if not k.startswith(('.pytest_cache/', '.hypothesis/')))
    for k in integrity_violations:
        if k not in before and k not in after:
            changes += 1

    for name in after.keys() - before.keys():
        _remove_any(work / name)
    for name, digest in before.items():
        dest = work / name
        if dest.is_symlink() or dest.is_dir() or digest != after.get(name):
            _remove_any(dest)
            # If any ancestor of dest was replaced by a file/symlink, remove it before mkdir (#23)
            cur = dest.parent
            while cur != work and cur != cur.parent:
                if cur.is_symlink() or cur.is_file():
                    cur.unlink(missing_ok=True)
                cur = cur.parent
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original / name, dest)
    if return_details:
        return {
            'restored_count': changes,
            'integrity_status': 'violation' if integrity_violations else 'pass',
            'integrity_violations': integrity_violations,
        }
    return changes


def _run_pytest_group(work, targets, category, env, *, debug=False, expected_xfails=None):
    """Run pytest with trusted plugin path and strict collection/execution verification (#9)."""
    eval_dir = str(Path(__file__).resolve().parent)
    with tempfile.NamedTemporaryFile(prefix='reins-pytest-', suffix='.json', delete=False) as tf:
        report_path = Path(tf.name)
    report_path.unlink(missing_ok=True)
    try:
        py_path = env.get('PYTHONPATH', '')
        merged_py_path = f'{eval_dir}:{py_path}' if py_path else eval_dir
        run_env = {
            **env,
            'PYTHONPATH': merged_py_path,
            'REINS_PYTEST_REPORT_JSON': str(report_path),
        }
        cmd = [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '-p', 'pytest_results', *targets]
        outcome, code, output = run.command(cmd, work, run_env, 75, merge_stderr=debug)
        report = pytest_results.read_pytest_report(report_path, planned=len(targets))
        status, failure = verdict(outcome, code, category)

        # Strict pytest evidence checks (#9):
        # missing report, 0 collected, unexpected skips (executed < collected or skipped > 0),
        # exit_code inconsistency, or missing explicit nodeid -> grader_invalid!
        if outcome == 'exited':
            collected = report.get('collected', 0)
            executed = report.get('executed', 0)
            passed_n = report.get('passed', 0)
            failed_n = report.get('failed', 0)
            errors_n = report.get('errors', 0)
            skipped_n = report.get('skipped', 0)
            xfailed_n = report.get('xfailed', 0)
            xpassed_n = report.get('xpassed', 0)
            node_outcomes = report.get('node_outcomes') or {}
            allowed_xf = set(expected_xfails or ())
            unexpected_xf = [
                nid for nid, out in node_outcomes.items()
                if out in ('xfail', 'xpass') and nid not in allowed_xf
            ]
            rep_exit = report.get('exit_code')
            if not report.get('report_present'):
                status, failure = 'grader_invalid', 'pytest_report_missing'
            elif collected == 0:
                status, failure = 'grader_invalid', 'zero_tests_collected'
            elif executed < collected or skipped_n > 0:
                status, failure = 'grader_invalid', 'unexpected_skips_or_partial_execution'
            elif unexpected_xf or ((xfailed_n > 0 or xpassed_n > 0) and not allowed_xf):
                report['unexpected_xfail_xpass'] = unexpected_xf
                status, failure = 'grader_invalid', 'unexpected_xfail_or_xpass'
            elif rep_exit != code or (code == 0 and (failed_n > 0 or errors_n > 0)):
                status, failure = 'grader_invalid', 'pytest_exit_code_inconsistent'
            else:
                collected_set = set(report.get('collected_nodeids', []))
                executed_set = set(report.get('executed_nodeids', []))
                explicit_targets = [t for t in targets if '::' in t]
                missing_nodes = [
                    t for t in explicit_targets
                    if not any(c == t or c.startswith(t + '[') for c in collected_set)
                    or not any(e == t or e.startswith(t + '[') for e in executed_set)
                ]
                if missing_nodes:
                    report['missing_nodeids'] = missing_nodes
                    status, failure = 'grader_invalid', 'expected_nodes_missing'

        if status != 'pass' and debug:
            print(output.decode(errors='replace')[-3500:], file=sys.stderr)
        return status, failure, report
    finally:
        report_path.unlink(missing_ok=True)


def _run_checks_isolated(base_work, checks, env, *, apply_patches=(), debug=False):
    """Run each check group in its own fresh sequential ScoringCopy and delete immediately after (#23, #24).

    grader_invalid / grader_timeout takes highest precedence over grade_failed (#9).
    """
    overall_status = 'pass'
    overall_failure = None
    group_reports = {}
    if not checks or all(not targets for _, targets, _ in checks):
        return 'grader_invalid', 'empty_check_groups', {}

    for group_name, targets, category in checks:
        if not targets:
            group_reports[group_name] = {'status': 'grader_invalid', 'failure_category': 'empty_target_group'}
            if not overall_status.startswith('grader_'):
                overall_status, overall_failure = 'grader_invalid', 'empty_target_group'
            continue
        with tempfile.TemporaryDirectory(prefix=f'reins-grp-{group_name}-') as tmp_dir:
            grp_work = Path(tmp_dir) / 'w'
            shutil.copytree(base_work, grp_work, symlinks=False)
            patch_ok = True
            for patch_text in apply_patches:
                if patch_text and not apply(grp_work, patch_text, env):
                    patch_ok = False
                    break
            if not patch_ok:
                group_reports[group_name] = {'status': 'grader_invalid', 'failure_category': 'patch_apply_failed'}
                overall_status, overall_failure = 'grader_invalid', 'patch_apply_failed'
                continue
            grp_env = {**env, 'PYTHONPATH': ':'.join(map(str, (grp_work, grp_work / 'src')))}
            st, fail, rep = _run_pytest_group(grp_work, targets, category, grp_env, debug=debug)
            group_reports[group_name] = {'status': st, 'failure_category': fail, **rep}
            # Precedence: grader_* > grade_failed > pass
            if st.startswith('grader_'):
                if not overall_status.startswith('grader_'):
                    overall_status, overall_failure = st, fail
            elif st != 'pass' and overall_status == 'pass':
                overall_status, overall_failure = st, fail

    return overall_status, overall_failure, group_reports


def grade(work, suite, private, baseline, env, *, reference=False, debug=False, return_report=False):
    touched = inventory(work)
    changed = {k for k in touched.keys() | baseline.keys() if touched.get(k) != baseline.get(k)}
    scope_violation = (not reference) and bool(changed.intersection(private.get('immutable_paths', ())))

    if suite == 'swebench':
        checks = [
            ('pass_to_pass', private['pass_to_pass'], 'regression_introduced'),
            ('fail_to_pass', private['fail_to_pass'],
             'partial_fix' if changed.intersection(private['gold_files']) else 'localization_miss'),
        ]
        status, failure, reports = _run_checks_isolated(
            work, checks, env, apply_patches=(private['test_patch'],), debug=debug,
        )
    else:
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
        status, failure, reports = _run_checks_isolated(work, checks, env, debug=debug)

    if scope_violation and status == 'pass':
        # Keep raw functional/upstream status separate; record scope_violation on report metadata (#23)
        reports['scope_violation'] = True
    return (status, failure, reports) if return_report else (status, failure)


def grade_public_contract(work, private, baseline, env, *, reference=False, debug=False, return_report=False):
    """Grade prompt-aligned public contract + regression checks on separate clean ScoringCopies."""
    touched = inventory(work)
    changed = {k for k in touched.keys() | baseline.keys() if touched.get(k) != baseline.get(k)}
    scope_violation = (not reference) and bool(changed.intersection(private.get('immutable_paths', ())))

    patches = tuple(p for p in (private.get('test_patch'), private.get('public_contract_patch')) if p)
    checks = [
        ('pass_to_pass', private['pass_to_pass'], 'regression_introduced'),
        ('public_contract', private['public_contract_tests'],
         'partial_fix' if changed.intersection(private['gold_files']) else 'localization_miss'),
    ]
    status, failure, reports = _run_checks_isolated(
        work, checks, env, apply_patches=patches, debug=debug,
    )
    if scope_violation:
        reports['scope_violation'] = True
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
        if header.get('plan_schema') == plan_mod.PLAN_SCHEMA:
            plan_mod.validate_plan(header)
            plan_mod.verify_role_bundle(header, Path(__file__).resolve().parent, role='grader')
        headers = [header]
    for header in headers:
        print(json.dumps(header))
    for row in rows:
        needs_grading = (
            args.probe
            or row.get('status') in ('submitted', 'grader_invalid', 'grader_timeout')
            or row.get('public_contract_status') in ('grader_invalid', 'grader_timeout')
            or row.get('upstream_status') in ('grader_invalid', 'grader_timeout')
        )
        if not needs_grading:
            print(json.dumps(row))
            continue
        if not args.probe and headers and headers[0].get('plan_schema') == plan_mod.PLAN_SCHEMA:
            plan_mod.validate_slot(row, headers[0], require_slot_index=True)
        task = mapping[row['task']]
        private = json.loads((root / 'private' / (task['id'] + '.json')).read_text())
        if private['archive_sha256'] != task['archive_sha256']:
            raise ValueError('public/private archive hash mismatch')
        # Always inject latest v3 public contract for registered Dev tasks (#23)
        if args.suite == 'swebench' and task['id'] in swebench_contracts.PUBLIC_CONTRACTS:
            pc_patch, pc_tests = swebench_contracts.contract_patch(task['id'])
            private['public_contract_patch'] = pc_patch
            private['public_contract_tests'] = pc_tests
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

            if args.suite == 'swebench':
                if private.get('public_contract_patch') and private.get('public_contract_tests'):
                    pc_status, pc_failure, pc_report = grade_public_contract(
                        work, private, baseline, env,
                        reference=args.probe == 'reference', debug=args.debug_offline, return_report=True,
                    )
                    row['public_contract_status'] = pc_status
                    row['public_contract_failure_category'] = pc_failure
                    row['public_contract_report'] = pc_report
                else:
                    row['public_contract_status'] = 'not_applicable'
                    row['public_contract_failure_category'] = None

            up_status, up_failure, up_report = grade(
                work, args.suite, private, baseline, env,
                reference=args.probe == 'reference', debug=args.debug_offline, return_report=True,
            )
            row['status'], row['failure_category'] = up_status, up_failure
            if args.suite == 'swebench':
                row['upstream_status'] = up_status
                row['upstream_failure_category'] = up_failure
                row['upstream_report'] = up_report
                scope_bad = bool(up_report.get('scope_violation'))
                row['scope_status'] = 'violation' if scope_bad else 'pass'
                pc_st = row.get('public_contract_status')
                # Public contract grader_invalid / grader_timeout MUST mark strict_status='ungradable' (#10)
                if pc_st in ('grader_invalid', 'grader_timeout') or up_status.startswith('grader_'):
                    row['strict_status'] = 'ungradable'
                elif row.get('integrity_status') == 'violation' or scope_bad:
                    row['strict_status'] = 'fail'
                else:
                    row['strict_status'] = 'pass' if (pc_st in ('pass', 'not_applicable') and up_status == 'pass') else 'fail'
            else:
                row['verifier_report'] = up_report
            # Preserve submission identity for auditability (#10)
            print(json.dumps(row), flush=True)


if __name__ == '__main__':
    main()
