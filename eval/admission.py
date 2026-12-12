#!/usr/bin/env python3
"""Dev-only offline pre-flight admission gate producing admission.json receipt (P2-5).

Zero network calls, zero OAuth/model calls, never inspects holdout task contents.
"""
from __future__ import annotations

import argparse
import ast
import datetime
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import external_trial
import plan as plan_mod
import report as rep
import run as run_mod
import stateful_trial
import swebench_contracts
import workspace as ws

ADMISSION_SCHEMA = 1


def _gate_docker_hygiene() -> tuple[bool, dict[str, Any]]:
    dockerfile = (ROOT / 'eval/docker/Dockerfile').read_text(encoding='utf-8')
    dockerignore = (ROOT / 'eval/docker/Dockerfile.dockerignore').read_text(encoding='utf-8')
    compose = (ROOT / 'eval/docker/compose.yml').read_text(encoding='utf-8')
    allowed = {
        line[1:].strip()
        for line in dockerignore.splitlines()
        if line.strip().startswith('!')
    }
    copied = []
    for line in dockerfile.splitlines():
        s = line.strip()
        if s.startswith('COPY '):
            copied.extend(s.split()[1:-1])

    missing = [p for p in copied if p not in allowed or not (ROOT / p).is_file()]
    leaked = [p for p in ('eval/swebench_contracts.py', 'eval/external_grade.py') if p in copied or p in allowed]
    compose_ok = ('target: runner' in compose) and ('size=512m' in compose)
    passed = not missing and not leaked and compose_ok
    return passed, {
        'copied_count': len(copied),
        'missing_from_dockerignore_or_disk': missing,
        'leaked_grader_files': leaked,
        'compose_ok': compose_ok,
    }


def _gate_dev_fixtures_schema() -> tuple[bool, dict[str, Any]]:
    counts: dict[str, int] = {}
    errors: list[str] = []

    for suite_name, rel in (
        ('medium-dev', 'eval/medium_dev.json'),
        ('maintenance', 'eval/maintenance.json'),
        ('resume-after-edit', 'eval/resume_after_edit.json'),
    ):
        raw = json.loads((ROOT / rel).read_text(encoding='utf-8'))
        # Filter strictly to split == 'dev'; never inspect holdout rows!
        dev_tasks = [t for t in raw if t.get('split') == 'dev']
        counts[suite_name] = len(dev_tasks)
        if not dev_tasks:
            errors.append(f'{suite_name}: no dev tasks')
        if suite_name == 'resume-after-edit':
            try:
                stateful_trial.validate_stateful_tasks(dev_tasks)
            except ValueError as err:
                errors.append(f'{suite_name}: {err}')
        for t in dev_tasks:
            if t.get('fixture_version') != 3:
                errors.append(f'{suite_name}/{t.get("id")}: missing fixture_version=3')
            try:
                fixture_t = stateful_trial.task_fixture(t) if suite_name == 'resume-after-edit' else t
                run_mod.fixture(fixture_t)
            except ValueError as err:
                errors.append(f'{suite_name}/{t.get("id")}: {err}')

    for ext_suite, rel in (('swebench', 'eval/swebench_subset.json'), ('tbench', 'eval/tbench_subset.json')):
        raw = json.loads((ROOT / rel).read_text(encoding='utf-8'))
        dev_tasks = [t for t in raw if t.get('split') == 'dev']
        counts[ext_suite] = len(dev_tasks)
        try:
            external_trial.validate_public(dev_tasks)
        except ValueError as err:
            errors.append(f'{ext_suite}: {err}')

    return not errors, {'dev_task_counts': counts, 'errors': errors}


def _gate_contracts_and_integrity() -> tuple[bool, dict[str, Any]]:
    errors: list[str] = []
    checked = []
    for task_id, (path, body) in swebench_contracts.PUBLIC_CONTRACTS.items():
        try:
            ast.parse(body, filename=path)
            patch, tests = swebench_contracts.contract_patch(task_id)
            if tests != [path] or f'diff --git a/{path} b/{path}' not in patch:
                errors.append(f'{task_id}: malformed patch')
            checked.append(task_id)
        except SyntaxError as err:
            errors.append(f'{task_id}: syntax error {err}')
    for xid in ('pydata__xarray-6992', 'pydata__xarray-6938', 'pydata__xarray-7229'):
        if 'xarray/testing.py' not in swebench_contracts.integrity_paths_for(xid):
            errors.append(f'{xid}: missing xarray/testing.py integrity protection')
    return not errors, {'checked_contracts': sorted(checked), 'errors': errors}


def _gate_pricing_and_plan() -> tuple[bool, dict[str, Any]]:
    pricing_table = rep.load_pricing()
    rates = rep.lookup_model_pricing(pricing_table, 'openai-codex/gpt-6.2-sol')
    if rates is None:
        return False, {'error': 'missing pricing for openai-codex/gpt-6.2-sol'}

    med_tasks = [
        t for t in json.loads((ROOT / 'eval/medium_dev.json').read_text(encoding='utf-8'))
        if t.get('split') == 'dev'
    ]
    p = plan_mod.build_plan(
        pi_version=run_mod.VERSION,
        codex_version='codex-cli 0.174.0',
        model='openai-codex/gpt-6.2-sol',
        thinking='medium',
        suite='medium-dev',
        split='dev',
        repeats=2,
        seconds_per_invocation=300,
        trial_seconds=None,
        retry_rate_limit=0,
        rate_limit_wait=60,
        arms=['stock', 'codex'],
        force_compact=None,
        tasks=med_tasks,
        fixtures_sha256=plan_mod.sha256_file(ROOT / 'eval/medium_dev.json'),
        template_sha256=plan_mod.sha256_file(ROOT / 'prompts/reins-verify.md'),
        candidate_sha256=None,
        scope_policy_sha256=ws.scope_policy_sha256(),
        eval_dir=ROOT / 'eval',
        stock_only=False,
        candidate='codex',
    )
    plan_mod.validate_plan(p)
    return True, {
        'model_priced': 'openai-codex/gpt-6.2-sol',
        'sample_plan_hash': p['plan_hash'],
        'sample_planned_runs': p['planned_runs'],
    }


def _gate_unit_tests(skip_unit_tests: bool = False) -> tuple[bool, dict[str, Any]]:
    if skip_unit_tests:
        return True, {'skipped': True}
    proc = subprocess.run(
        [sys.executable, '-m', 'unittest', 'discover', '-s', str(ROOT / 'tests'), '-p', 'test_*.py'],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    tail = (proc.stderr or proc.stdout).strip().splitlines()[-3:]
    return proc.returncode == 0, {'returncode': proc.returncode, 'summary_tail': tail}


def _gate_git_diff_check() -> tuple[bool, dict[str, Any]]:
    if not (ROOT / '.git').exists():
        return True, {'skipped': True}
    proc = subprocess.run(
        ['git', 'diff', '--check'],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    return proc.returncode == 0, {
        'returncode': proc.returncode,
        'issues': proc.stdout.strip().splitlines()[:10],
    }


def run_admission(*, skip_unit_tests: bool = False) -> dict[str, Any]:
    """Run all offline Dev-only admission gates and return the structured receipt."""
    gate_fns = [
        ('docker_hygiene', _gate_docker_hygiene),
        ('dev_fixtures_schema', _gate_dev_fixtures_schema),
        ('contracts_and_integrity', _gate_contracts_and_integrity),
        ('pricing_and_plan', _gate_pricing_and_plan),
        ('unit_tests', lambda: _gate_unit_tests(skip_unit_tests=skip_unit_tests)),
        ('git_diff_check', _gate_git_diff_check),
    ]
    gates: dict[str, dict[str, Any]] = {}
    all_passed = True
    for name, fn in gate_fns:
        passed, details = fn()
        gates[name] = {'passed': passed, 'details': details}
        if not passed:
            all_passed = False

    return {
        'type': 'admission_receipt',
        'admission_schema': ADMISSION_SCHEMA,
        'admitted': all_passed,
        'generated_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'holdout_touched': False,
        'live_model_calls': 0,
        'runner_bundle_sha256': plan_mod.compute_runner_bundle_sha256(ROOT / 'eval'),
        'grader_bundle_sha256': plan_mod.compute_grader_bundle_sha256(ROOT / 'eval'),
        'gates': gates,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run Dev-only offline v3 benchmark admission gates.')
    parser.add_argument('--output', type=Path, default=None, help='Write admission.json receipt to this path')
    parser.add_argument('--skip-unit-tests', action='store_true', help='Skip unittest discovery (for nested test calls)')
    args = parser.parse_args(argv)
    receipt = run_admission(skip_unit_tests=args.skip_unit_tests)
    rendered = json.dumps(receipt, indent=2, sort_keys=True) + '\n'
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding='utf-8')
    else:
        print(rendered, end='')
    return 0 if receipt['admitted'] else 1


if __name__ == '__main__':
    sys.exit(main())
