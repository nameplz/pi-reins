#!/usr/bin/env python3
"""Dev-only offline pre-flight admission gate producing admission.json receipt (#1, #2, #3, #4).

Strictly reads ONLY pure Dev manifests (never opens mixed manifests containing holdout splits),
tracks observed file reads and subprocess calls (never hardcodes holdout_touched/live_model_calls),
and verifies Docker image isolation + real Dev fixtures/mutants/fault-injection/tests.
"""
from __future__ import annotations

import argparse
import ast
import datetime
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'eval'))

import external_trial
import plan as plan_mod
import report as rep
import run as run_mod
import stateful_trial
import swebench_contracts
import workspace as ws

ADMISSION_SCHEMA = 1

# Strictly pure Dev-only manifests (zero holdout records in these files; mixed manifests are NEVER opened)
PURE_DEV_MANIFESTS = (
    ('medium-dev', 'eval/public/medium_dev.json'),
    ('resume-after-edit', 'eval/public/resume_after_edit.json'),
)

LOCAL_DEV_MANIFESTS = {
    'medium-dev': 'eval/medium_dev.json',
    'resume-after-edit': 'eval/resume_after_edit.json',
    'project': 'eval/project.json',
    'project-long': 'eval/project-long.json',
    'recovery': 'eval/project.json',
    'compaction': 'eval/compaction.json',
    'upstream': 'eval/upstream.json',
}
MIXED_MANIFEST_SUITES = ('smoke', 'maintenance', 'stateful', 'swebench', 'tbench')

# Dev-only unit test modules (excludes legacy mixed-manifest tests test_eval.py / test_benchmark_v2.py)
DEV_ONLY_TEST_MODULES = (
    'tests.test_attempts',
    'tests.test_export_submission',
    'tests.test_medium_dev',
    'tests.test_plan',
    'tests.test_report_v3',
    'tests.test_resume',
    'tests.test_runner_integration',
    'tests.test_swebench_contracts',
    'tests.test_telemetry',
    'tests.test_workspace',
)


class _AuditObserver:
    """Observes actual file reads and subprocess invocations during admission (no hardcoded claims)."""

    def __init__(self):
        self.files_read: list[str] = []
        self.holdout_records_seen: int = 0
        self.provider_calls: int = 0
        self.manifest_digests: dict[Path, str] = {}

    def read_json(self, path: Path) -> Any:
        rel = str(path.resolve())
        self.files_read.append(rel)
        raw = path.read_bytes()
        self.manifest_digests[path.resolve()] = plan_mod.sha256_bytes(raw)
        data = json.loads(raw)
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get('split') == 'holdout':
                    self.holdout_records_seen += 1
        return data

    def run_local(self, argv: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess:
        exe = Path(argv[0]).name.lower() if argv else ''
        if exe in ('pi', 'codex'):
            self.provider_calls += 1
        return subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, check=False, timeout=timeout)

    @property
    def holdout_touched(self) -> bool:
        return self.holdout_records_seen > 0 or any('holdout' in p.lower() for p in self.files_read)


def _gate_dev_isolation(obs: _AuditObserver) -> tuple[bool, dict[str, Any]]:
    counts: dict[str, int] = {}
    errors: list[str] = []

    for suite_name, rel in PURE_DEV_MANIFESTS:
        path = ROOT / rel
        data = obs.read_json(path)
        if not isinstance(data, list) or not data:
            errors.append(f'{suite_name}: empty manifest')
            continue
        holdouts = [t.get('id') for t in data if isinstance(t, dict) and t.get('split') != 'dev']
        if holdouts:
            errors.append(f'{suite_name}: contains non-dev entries: {holdouts}')
        counts[suite_name] = len(data)
        if suite_name in ('swebench', 'tbench'):
            try:
                external_trial.validate_public(data)
            except ValueError as err:
                errors.append(f'{suite_name}: {err}')
        elif suite_name == 'resume-after-edit':
            try:
                stateful_trial.validate_stateful_tasks(data, allow_public_only=True)
            except ValueError as err:
                errors.append(f'{suite_name}: {err}')
            for t in data:
                try:
                    run_mod.fixture(stateful_trial.task_fixture(t))
                except ValueError as err:
                    errors.append(f'{suite_name}/{t.get("id")}: {err}')
        else:
            for t in data:
                try:
                    run_mod.fixture(t)
                except ValueError as err:
                    errors.append(f'{suite_name}/{t.get("id")}: {err}')

    passed = (not errors) and (not obs.holdout_touched)
    return passed, {
        'dev_task_counts': counts,
        'holdout_records_seen': obs.holdout_records_seen,
        'errors': errors,
    }


def _read_dev_manifest(obs: _AuditObserver, path: Path) -> list[dict]:
    mixed_paths = {run_mod.SUITES[suite].resolve() for suite in MIXED_MANIFEST_SUITES}
    if path.resolve() in mixed_paths:
        raise ValueError('admission requires a physically Dev-only manifest')
    tasks = obs.read_json(path)
    if not isinstance(tasks, list) or not tasks or any(
        not isinstance(task, dict) or task.get('split') != 'dev' for task in tasks
    ):
        raise ValueError(f'{path.name}: expected a nonempty Dev-only manifest')
    ids = [task['id'] for task in tasks]
    if len(set(ids)) != len(ids):
        raise ValueError(f'{path.name}: duplicate task IDs')
    return tasks


def _gate_docker_image_isolation(obs: _AuditObserver, *, require_docker: bool = False) -> tuple[bool, dict[str, Any]]:
    dockerfile = (ROOT / 'eval/docker/Dockerfile').read_text(encoding='utf-8')
    dockerignore = (ROOT / 'eval/docker/Dockerfile.dockerignore').read_text(encoding='utf-8')
    compose = (ROOT / 'eval/docker/compose.yml').read_text(encoding='utf-8')
    allowed = {line[1:].strip() for line in dockerignore.splitlines() if line.strip().startswith('!')}
    copied = []
    for line in dockerfile.splitlines():
        s = line.strip()
        if s.startswith('COPY '):
            copied.extend(s.split()[1:-1])

    missing = [p for p in copied if p not in allowed or not (ROOT / p).is_file()]
    leaked = [p for p in ('eval/swebench_contracts.py', 'eval/external_grade.py', 'eval/pytest_results.py')
              if p in copied or p in allowed]
    compose_ok = ('target: runner' in compose) and ('size=512m' in compose) and ('profiles: [project]' in compose)
    static_ok = (not missing) and (not leaked) and compose_ok

    docker_checked = False
    runner_image_ok = None
    grader_image_ok = None
    docker_errors: list[str] = []

    if shutil.which('docker'):
        # Check if built v3 images exist locally
        img_probe = obs.run_local(['docker', 'images', '--format', '{{.Repository}}:{{.Tag}}'], timeout=15)
        images = set(img_probe.stdout.splitlines()) if img_probe.returncode == 0 else set()
        if 'pi-reins-runner:v3' in images and 'pi-reins-grader:v3' in images:
            docker_checked = True
            # Verify runner image imports cleanly and has ZERO hidden grades, ZERO holdout, ZERO grader files (#4)
            r_cmd = [
                'docker', 'run', '--rm', '--network', 'none', 'pi-reins-runner:v3',
                '/opt/reins-venv/bin/python3', '-c',
                (
                    'import json, pathlib, sys\n'
                    'sys.path.insert(0, "/opt/reins/eval")\n'
                    'import run, plan, workspace, telemetry, codex_adapter, external_trial, stateful_trial\n'
                    'assert not pathlib.Path("/opt/reins/eval/swebench_contracts.py").exists()\n'
                    'assert not pathlib.Path("/opt/reins/eval/external_grade.py").exists()\n'
                    'assert not pathlib.Path("/opt/reins/eval/medium_dev.json").exists()\n'
                    'assert not pathlib.Path("/opt/reins/eval/maintenance.json").exists()\n'
                    'assert not pathlib.Path("/opt/reins/eval/tasks.json").exists()\n'
                    'assert pathlib.Path("/opt/reins/eval/public/medium_dev.json").is_file()\n'
                    'HIDDEN = {"grade", "functional_grade", "constraint_grade", "reference_patch", "test_patch"}\n'
                    'for p in pathlib.Path("/opt/reins/eval").rglob("*.json"):\n'
                    '    d = json.loads(p.read_text())\n'
                    '    if isinstance(d, list):\n'
                    '        for t in d:\n'
                    '            assert t.get("split") != "holdout", f"holdout in {p}"\n'
                    '            assert not (HIDDEN & set(t)), f"hidden keys in {p}"\n'
                    'print("RUNNER_ISOLATION_OK")\n'
                ),
            ]
            r_res = obs.run_local(r_cmd, timeout=30)
            runner_image_ok = (r_res.returncode == 0 and 'RUNNER_ISOLATION_OK' in r_res.stdout)
            if not runner_image_ok:
                docker_errors.append(f'runner_image_check_failed: {(r_res.stderr or r_res.stdout).strip()[:200]}')

            g_cmd = [
                'docker', 'run', '--rm', '--network', 'none', 'pi-reins-grader:v3',
                'python3', '-c',
                'import sys; sys.path.insert(0, "/opt/reins/eval"); import external_grade, pytest_results, swebench_contracts; print("GRADER_OK")',
            ]
            g_res = obs.run_local(g_cmd, timeout=30)
            grader_image_ok = (g_res.returncode == 0 and 'GRADER_OK' in g_res.stdout)
            if not grader_image_ok:
                docker_errors.append(f'grader_image_check_failed: {(g_res.stderr or g_res.stdout).strip()[:200]}')
        elif require_docker and img_probe.returncode != 0:
            docker_errors.append(f'docker image probe failed: {img_probe.stderr.strip()[:240]}')
        elif require_docker:
            docker_errors.append('pi-reins-runner:v3 or pi-reins-grader:v3 image not built locally')
    elif require_docker:
        docker_errors.append('docker CLI not available')

    passed = static_ok and (not docker_errors) and (not require_docker or (runner_image_ok is True and grader_image_ok is True))
    return passed, {
        'copied_count': len(copied),
        'missing_from_dockerignore_or_disk': missing,
        'leaked_grader_files': leaked,
        'compose_ok': compose_ok,
        'docker_checked': docker_checked,
        'runner_image_ok': runner_image_ok,
        'grader_image_ok': grader_image_ok,
        'errors': docker_errors,
    }


def _gate_dev_fixtures_and_mutants(
    obs: _AuditObserver, *, plan: dict | None, dev_manifest: Path | None, upstream_root: Path | None,
) -> tuple[bool, dict[str, Any]]:
    from compaction_trial import task_fixture as compaction_fixture
    from tests.test_v3_local_grades import verify_dev_task

    public_manifests = dict(PURE_DEV_MANIFESTS)
    evidence: dict[str, dict] = {}
    errors = []
    unverified_suites = {}
    suites = dict(LOCAL_DEV_MANIFESTS)
    plan_suite = plan['suite'] if plan else None
    if upstream_root is None:
        del suites['upstream']
        reason = '--upstream-root must contain the pinned archives and reference repositories'
        unverified_suites['upstream'] = reason
        if plan_suite == 'upstream':
            errors.append(f'upstream: {reason}')
    if plan_suite in ('smoke', 'maintenance', 'stateful'):
        suites[plan_suite] = dev_manifest
    elif plan_suite in ('swebench', 'tbench'):
        reason = 'admission has no reference verification for this suite'
        unverified_suites[plan_suite] = reason
        errors.append(f'{plan_suite}: {reason}')
    for suite, path in suites.items():
        if path is None:
            errors.append(f'{suite}: supply a physically Dev-only --dev-manifest for this plan')
            continue
        path = ROOT / path
        try:
            private_tasks = _read_dev_manifest(obs, path)
            digest = obs.manifest_digests[path.resolve()]
            if suite in public_manifests:
                public_path = ROOT / public_manifests[suite]
                public = _read_dev_manifest(obs, public_path)
                private_only = {'grade', 'functional_grade', 'constraint_grade'}
                if public != [{k: v for k, v in task.items() if k not in private_only} for task in private_tasks]:
                    raise ValueError('public and private fixture bodies or task order differ')
                modes = ('external_local', 'inline')
                acceptable_digests = {digest, obs.manifest_digests[public_path.resolve()]}
                if suite == plan_suite and (plan['grade_mode'] == 'external_local'
                                            or plan['fixtures_sha256'] != digest):
                    acceptable_digests = {obs.manifest_digests[public_path.resolve()]}
                    if plan['private_manifest_sha256'] != digest:
                        raise ValueError('plan must bind the verified private manifest digest')
            else:
                modes = ('inline',)
                acceptable_digests = {digest}
            if suite == 'recovery':
                private_tasks = [run_mod.recovery_fixture(private_tasks)]
                acceptable_digests = {plan_mod.sha256_bytes(json.dumps(private_tasks, sort_keys=True).encode())}
            if suite in run_mod.PINNED_PROJECT_SUITES:
                files = run_mod.project_files(ROOT)
                private_tasks = [run_mod.pinned_fixture(task, files) for task in private_tasks]
            if suite == 'upstream':
                private_tasks = [{**task, 'files': run_mod.upstream_files(task, upstream_root)} for task in private_tasks]
            if suite == 'compaction':
                private_tasks = [compaction_fixture(task) for task in private_tasks]
            plan_tasks = ([stateful_trial.task_fixture(task) for task in private_tasks]
                          if suite in run_mod.STATEFUL_SUITES else private_tasks)
            if suite == plan_suite and (
                plan['fixtures_sha256'] not in acceptable_digests
                or plan['task_ids'] != [t['id'] for t in private_tasks]
                or plan['task_fingerprints'] != {t['id']: plan_mod.task_fingerprint(t) for t in plan_tasks}
                or plan['grade_mode'] not in modes
            ):
                raise ValueError('plan does not match the Dev fixtures and grade mode tested by admission')
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as err:
            errors.append(f'{suite}: {err}')
            continue
        for task in private_tasks:
            for mode in modes:
                name = f'{suite}/{task["id"]}/{mode}'
                try:
                    evidence[name] = verify_dev_task(suite, task, mode=mode, upstream_root=upstream_root)
                except (AssertionError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as err:
                    errors.append(f'{name}: {err}')

    proc = obs.run_local([
        sys.executable, '-B', '-m', 'unittest', '-v',
        'tests.test_v3_local_grades.V3LocalGradeTests.test_process_isolation_and_grader_faults',
        'tests.test_review3_reentry.Review3ReentryTests.test_public_runner_submit_and_local_grade_roundtrip',
        'tests.test_review3_reentry.Review3ReentryTests.test_public_resume_after_edit_submits_without_keyerror_and_grades_privately',
    ], timeout=90)
    tail = (proc.stderr or proc.stdout).strip().splitlines()[-3:]
    return not errors and proc.returncode == 0, {
        'cases': evidence, 'unverified_suites': unverified_suites, 'errors': errors,
        'returncode': proc.returncode, 'summary_tail': tail,
    }


def _gate_contracts_and_pytest_collection(obs: _AuditObserver) -> tuple[bool, dict[str, Any]]:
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
    proc = obs.run_local([sys.executable, '-B', '-m', 'unittest', 'tests.test_swebench_contracts'], timeout=30)
    if proc.returncode != 0:
        errors.append('test_swebench_contracts failed')
    return not errors, {'checked_contracts': sorted(checked), 'errors': errors}


def _gate_fault_injection_and_plan(obs: _AuditObserver, *, plan_path: Path | None = None) -> tuple[bool, dict[str, Any]]:
    pricing_table = rep.load_pricing()
    rates = rep.lookup_model_pricing(pricing_table, 'openai-codex/gpt-6.2-sol')
    if rates is None:
        return False, {'error': 'missing pricing for openai-codex/gpt-6.2-sol'}

    if plan_path is not None:
        p = plan_mod.load_plan(plan_path)
        if p.get('split') != 'dev':
            return False, {'error': f'admission only permits dev split, got {p.get("split")!r}'}
        plan_mod.verify_role_bundle(p, ROOT / 'eval', role='runner')
        plan_mod.verify_role_bundle(p, ROOT / 'eval', role='grader')
    else:
        med_tasks = obs.read_json(ROOT / 'eval/public/medium_dev.json')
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
            fixtures_sha256=plan_mod.sha256_file(ROOT / 'eval/public/medium_dev.json'),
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
        'plan_hash': p['plan_hash'],
        'planned_runs': p['planned_runs'],
        'pricing_sha256': pricing_table.get('pricing_sha256'),
    }


def _gate_dev_unit_tests(obs: _AuditObserver, *, skip_unit_tests: bool = False) -> tuple[bool, dict[str, Any]]:
    if skip_unit_tests:
        # Skipping a mandatory gate MUST fail admission (#1)
        return False, {'skipped': True}
    proc = obs.run_local([sys.executable, '-B', '-m', 'unittest', *DEV_ONLY_TEST_MODULES], timeout=120)
    tail = (proc.stderr or proc.stdout).strip().splitlines()[-3:]
    return proc.returncode == 0, {'returncode': proc.returncode, 'modules': len(DEV_ONLY_TEST_MODULES), 'summary_tail': tail}


def _gate_git_diff_check(obs: _AuditObserver) -> tuple[bool, dict[str, Any]]:
    if not (ROOT / '.git').exists():
        return True, {'skipped': False, 'git_repo': False}
    proc = obs.run_local(['git', 'diff', '--check'], timeout=15)
    return proc.returncode == 0, {
        'returncode': proc.returncode,
        'issues': proc.stdout.strip().splitlines()[:10],
    }


def run_admission(
    *,
    plan_path: Path | None = None,
    require_docker: bool = False,
    skip_unit_tests: bool = False,
    dev_manifest: Path | None = None,
    upstream_root: Path | None = None,
) -> dict[str, Any]:
    """Run all 7 offline Dev-only admission gates and return an auditable receipt."""
    obs = _AuditObserver()
    plan = plan_mod.load_plan(plan_path) if plan_path else None
    dev_manifest = dev_manifest.resolve() if dev_manifest else None
    gate_fns = [
        ('dev_isolation', lambda: _gate_dev_isolation(obs)),
        ('docker_image_isolation', lambda: _gate_docker_image_isolation(obs, require_docker=require_docker)),
        ('dev_fixtures_and_mutants', lambda: _gate_dev_fixtures_and_mutants(
            obs, plan=plan, dev_manifest=dev_manifest, upstream_root=upstream_root,
        )),
        ('contracts_and_pytest_collection', lambda: _gate_contracts_and_pytest_collection(obs)),
        ('fault_injection_and_plan', lambda: _gate_fault_injection_and_plan(obs, plan_path=plan_path)),
        ('dev_unit_tests', lambda: _gate_dev_unit_tests(obs, skip_unit_tests=skip_unit_tests)),
        ('git_diff_check', lambda: _gate_git_diff_check(obs)),
    ]
    gates: dict[str, dict[str, Any]] = {}
    all_passed = True
    for name, fn in gate_fns:
        passed, details = fn()
        gates[name] = {'passed': passed, 'details': details}
        if not passed or details.get('skipped') is True:
            all_passed = False

    if obs.holdout_touched or obs.provider_calls > 0:
        all_passed = False

    bound_plan_hash = gates['fault_injection_and_plan']['details'].get('plan_hash') if plan_path is not None else None
    return {
        'type': 'admission_receipt',
        'admission_schema': ADMISSION_SCHEMA,
        'admitted': all_passed,
        'plan_hash': bound_plan_hash,
        'generated_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'holdout_touched': obs.holdout_touched,
        'observed_files_count': len(obs.files_read),
        'live_model_calls': obs.provider_calls,
        'runner_bundle_sha256': plan_mod.compute_runner_bundle_sha256(ROOT / 'eval', strict=True),
        'grader_bundle_sha256': plan_mod.compute_grader_bundle_sha256(ROOT / 'eval', strict=True),
        'gates': gates,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run Dev-only offline v3 benchmark admission gates.')
    parser.add_argument('--plan', type=Path, default=None, help='Optional canonical plan.json to bind into receipt')
    parser.add_argument('--output', type=Path, default=None, help='Write admission.json receipt to this path')
    parser.add_argument('--require-docker', action='store_true', help='Require local pi-reins-runner:v3 and pi-reins-grader:v3 image checks')
    parser.add_argument('--skip-unit-tests', action='store_true', help='Skip unit test gate (marks admitted=false)')
    parser.add_argument('--dev-manifest', type=Path, help='Physically Dev-only manifest for a plan from a split suite')
    parser.add_argument('--upstream-root', type=Path, help='Pinned upstream archives and reference repositories')
    args = parser.parse_args(argv)
    receipt = run_admission(
        plan_path=args.plan,
        require_docker=args.require_docker,
        skip_unit_tests=args.skip_unit_tests,
        dev_manifest=args.dev_manifest,
        upstream_root=args.upstream_root,
    )
    rendered = json.dumps(receipt, indent=2, sort_keys=True) + '\n'
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding='utf-8')
    else:
        print(rendered, end='')
    return 0 if receipt['admitted'] else 1


if __name__ == '__main__':
    sys.exit(main())
