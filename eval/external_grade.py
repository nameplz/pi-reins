"""Grade public submissions in a fresh, credential-free and network-disabled container."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from external_trial import sha256, unpack, validate_public
import run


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


def restore_workspace_tests(work, original, private):
    """Remove submitted test edits from the scoring copy without discarding source edits."""
    def protected(name):
        return (name.startswith(tuple(private.get('protected_roots', ())))
                or Path(name).name == 'conftest.py' or name.startswith(('.pytest_cache/', '.hypothesis/')))

    before = {k: v for k, v in inventory(original).items() if protected(k)}
    after = {k: v for k, v in inventory(work).items() if protected(k)}
    changes = sum(before.get(k) != after.get(k) for k in before.keys() | after.keys()
                  if not k.startswith(('.pytest_cache/', '.hypothesis/')))
    for name in after.keys() - before.keys():
        (work / name).unlink()
    for name, digest in before.items():
        if digest != after.get(name):
            dest = work / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original / name, dest)
    return changes


def grade(work, suite, private, baseline, env, *, reference=False, debug=False):
    if suite == 'swebench':
        touched = inventory(work)
        changed = {k for k in touched.keys() | baseline.keys() if touched.get(k) != baseline.get(k)}
        if not reference and changed.intersection(private['immutable_paths']):
            return 'scope_violation', 'scope_violation'
        if not apply(work, private['test_patch'], env):
            return 'grader_invalid', 'patch_apply_failed'
        env = {**env, 'PYTHONPATH': ':'.join(map(str, (work, work / 'src')))}
        checks = [(private['pass_to_pass'], 'regression_introduced'), (private['fail_to_pass'],
                  'partial_fix' if changed.intersection(private['gold_files']) else 'localization_miss')]
    else:
        if not reference and any(inventory(work).get(k) != baseline.get(k) for k in private['immutable_paths']):
            return 'scope_violation', 'scope_violation'
        grader_dir = work.parent / 'verifier'
        grader_dir.mkdir()
        for name, content in private['test_files'].items():
            if name not in ('test_outputs.py', 'test.py'):
                raise ValueError('unexpected verifier file')
            if name == 'test.py':
                (work / name).write_text(content)
            else:
                (grader_dir / name).write_text(content)
        checks = [([str(grader_dir / 'test_outputs.py')], 'test_failed')]
    for targets, category in checks:
        if not targets:
            continue
        cmd = [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', *targets]
        outcome, code, output = run.command(cmd, work, env, 75, merge_stderr=debug)
        status, failure = verdict(outcome, code, category)
        if status != 'pass':
            if debug:
                print(output.decode(errors='replace')[-3500:], file=sys.stderr)
            return status, failure
    return 'pass', None


def grade_public_contract(work, private, baseline, env, *, reference=False, debug=False):
    """Grade only the prompt-aligned public contract + regression checks on a clean copy of work."""
    touched = inventory(work)
    changed = {k for k in touched.keys() | baseline.keys() if touched.get(k) != baseline.get(k)}
    if not reference and changed.intersection(private['immutable_paths']):
        return 'scope_violation', 'scope_violation'
    # Apply upstream test_patch too so pass_to_pass regression nodes defined by test_patch exist,
    # then evaluate pass_to_pass + public_contract_tests (not upstream fail_to_pass).
    if private.get('test_patch') and not apply(work, private['test_patch'], env):
        return 'grader_invalid', 'patch_apply_failed'
    if not apply(work, private['public_contract_patch'], env):
        return 'grader_invalid', 'patch_apply_failed'
    env = {**env, 'PYTHONPATH': ':'.join(map(str, (work, work / 'src')))}
    checks = [
        (private['pass_to_pass'], 'regression_introduced'),
        (private['public_contract_tests'],
         'partial_fix' if changed.intersection(private['gold_files']) else 'localization_miss'),
    ]
    for targets, category in checks:
        if not targets:
            continue
        cmd = [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', *targets]
        outcome, code, output = run.command(cmd, work, env, 75, merge_stderr=debug)
        status, failure = verdict(outcome, code, category)
        if status != 'pass':
            if debug:
                print(output.decode(errors='replace')[-3500:], file=sys.stderr)
            return status, failure
    return 'pass', None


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
                    row['restored_test_paths'] = restore_workspace_tests(work, tmp / 'work', private)
            if args.suite == 'swebench' and private.get('public_contract_patch') and private.get('public_contract_tests'):
                contract_work = tmp / 'contract_work'
                shutil.copytree(work, contract_work, symlinks=False)
                pc_status, pc_failure = grade_public_contract(
                    contract_work, private, baseline, env,
                    reference=args.probe == 'reference', debug=args.debug_offline,
                )
                row['public_contract_status'] = pc_status
                row['public_contract_failure_category'] = pc_failure
            row['status'], row['failure_category'] = grade(work, args.suite, private, baseline, env,
                                                            reference=args.probe == 'reference', debug=args.debug_offline)
            if args.suite == 'swebench':
                row['upstream_status'] = row['status']
                row['upstream_failure_category'] = row['failure_category']
            row.pop('submission', None)
            row.pop('submission_sha256', None)
            print(json.dumps(row), flush=True)


if __name__ == '__main__':
    main()
