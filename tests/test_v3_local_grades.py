import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'eval'))
import external_trial
import compaction_trial
import local_grade
import run
import stateful_trial
import workspace


def grade_submission(task, edits, suite, *, mode='external_local'):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work = root / 'submission'
        work.mkdir()
        prepared = task
        if suite in run.STATEFUL_SUITES:
            prepared = stateful_trial.task_fixture(task)
        snapshot = run.prepare(work, prepared)
        before = workspace.snapshot_workspace(work)
        _, editable = snapshot
        if not edits.keys() <= editable:
            raise ValueError('reference edits outside task scope')
        for path, body in edits.items():
            if body is None:
                (work / path).unlink()
            else:
                (work / path).write_text(body, encoding='utf-8')
        if mode == 'inline':
            env = run.clean_env(root)
            if suite in run.STATEFUL_SUITES:
                return stateful_trial.grade_stateful_v3(work, prepared, snapshot, before, env, run)
            return run.grade_v3(work, task, snapshot, before, env)
        if mode != 'external_local':
            raise ValueError(f'unknown local grade mode {mode}')
        tar = root / 'submission.tar'
        external_trial.pack(work, tar)
        return local_grade.grade_local_submission(task, tar, suite=suite)


def project_reference(task):
    files = task['files']
    if task['id'] == 'reject-invalid-trial-identity':
        report = files['eval/report.py'].replace(
            "    task_ids = header.get('task_ids')",
            """    if any(not isinstance(row['task'], str) or not row['task']
           or type(row['repetition']) is not int for row in runs):
        raise ValueError('invalid trial identity')
    task_ids = header.get('task_ids')""",
        ).replace(
            'not isinstance(task_ids, list) or len(set(task_ids)) != len(task_ids)',
            '''(not isinstance(task_ids, list)
            or any(not isinstance(task, str) or not task for task in task_ids)
            or len(set(task_ids)) != len(task_ids))''',
        )
        return {'eval/report.py': report}
    runner = files['eval/run.py'].replace(
        "        'assistant_reported_tokens': tokens,",
        """        'assistant_usage_coverage': {
            'messages': len(messages),
            'reported': sum(type(u.get('totalTokens')) is int and u['totalTokens'] > 0 for u in usage),
        },
        'assistant_reported_tokens': tokens,""",
    )
    if task['id'] == 'explain-missing-token-telemetry':
        return {'eval/run.py': runner}
    report = files['eval/report.py'].replace(
        "    markers = [m.get('visible_check_pass_markers') for m in metrics]",
        """    markers = [m.get('visible_check_pass_markers') for m in metrics]
    coverage = [m.get('assistant_usage_coverage') for m in metrics]
    merged = None
    if coverage and all(isinstance(c, dict) and counter(c.get('messages'))
                        and counter(c.get('reported')) and c['reported'] <= c['messages']
                        for c in coverage):
        merged = {key: sum(c[key] for c in coverage) for key in ('messages', 'reported')}""",
    ).replace("        'runs': len(rows),", "        'assistant_usage_coverage': merged,\n        'runs': len(rows),")
    return {
        'eval/run.py': runner,
        'eval/report.py': report,
        'tests/test_usage_coverage.py': """import unittest
from eval.report import arm_metrics
from eval.run import summarize


class UsageCoverageTest(unittest.TestCase):
    def test_empty_and_legacy_usage(self):
        self.assertEqual(summarize(b'{"type":"session"}\\n')['assistant_usage_coverage'], {'messages': 0, 'reported': 0})
        self.assertIsNone(arm_metrics([{'metrics': {}, 'pi_seconds': 1, 'status': 'pass'}])
                          ['assistant_usage_coverage'])
""",
        'docs/evaluation.md': files['docs/evaluation.md'] + (
            '\nThe assistant_usage_coverage field counts all assistant messages and those with measured usage. '
            'The arm summary is null if any run has missing or malformed coverage.\n'
        ),
    }


UPSTREAM_REFS = {
    'click-context-settings': ('click', 'fdb65f4809719580436acb067410cec64433e5de'),
    'packaging-syntax-error-details': ('packaging', '0efe21aa398df645c259ee31e54a8a4400b1fc6b'),
}


def upstream_reference(task, root):
    repo, commit = UPSTREAM_REFS[task['id']]
    return {
        path: subprocess.check_output(['git', '-C', str(root / repo), 'show', f'{commit}:{path}'], text=True)
        for path in task['editable']
    }


class V3LocalGradeTests(unittest.TestCase):
    def test_process_isolation_and_grader_faults(self):
        task = {
            'id': 'independent-probes',
            'editable': ['app.py'],
            'files': {'app.py': 'answer = 42'},
            'visible': (
                'import builtins\nfrom pathlib import Path\n'
                'from app import answer\nassert answer == 42\n'
                'builtins._reins_visible = True\nPath("visible.tmp").touch()'
            ),
            'grade': (
                'import builtins\nfrom pathlib import Path\n'
                'assert "_reins_visible" not in list(vars(builtins))\n'
                'assert not Path("visible.tmp").exists()\n'
                'from app import answer\nassert answer == 42'
            ),
        }
        for mode in ('inline', 'external_local'):
            with self.subTest(mode=mode):
                result = grade_submission(task, {}, 'medium-dev', mode=mode)
                self.assertEqual(result['status'], 'pass', result)
                for script, error in (
                    ('assert answer == 42', 'NameError'),
                    ('import missing_fixture', 'ModuleNotFoundError'),
                    ('from pathlib import Path\nPath("missing-fixture").read_text()', 'FileNotFoundError'),
                    ('import os\nos._exit(1)', None),
                    ('import os, signal\nos.kill(os.getpid(), signal.SIGKILL)', None),
                    ('def bad syntax', 'SyntaxError'),
                ):
                    with self.subTest(script=script):
                        result = grade_submission({**task, 'grade': script}, {}, 'medium-dev', mode=mode)
                        self.assertEqual(result['status'], 'grader_invalid', result)
                        self.assertEqual(result['functional_status'], 'grader_error')
                        self.assertEqual(result['checks']['hidden_grade']['error_type'], error)
                for script in (
                    'answer = 41',
                    'answer = undefined',
                    'answer =',
                    'import io, sys\nsys.stdout = io.StringIO()\nraise ValueError',
                ):
                    with self.subTest(submission=script):
                        result = grade_submission(task, {'app.py': script}, 'medium-dev', mode=mode)
                        self.assertEqual((result['status'], result['functional_status']), ('grade_failed', 'fail'), result)

    def test_visible_output_does_not_override_probe_verdicts(self):
        task = {
            'id': 'probe-output',
            'editable': ['app.py'],
            'files': {'app.py': 'answer = 42'},
            'visible': 'from app import answer\nassert answer > 0',
            'grade': 'from app import answer\nassert answer == 42',
        }
        no_flush = 'import sys\nclass Stream:\n    def write(self, text): pass\nsys.stdout = Stream()\n'
        for mode in ('inline', 'external_local'):
            for prelude, exit_code in (('print("pass")\n', 0), ('print(end="partial")\n', 0), (no_flush, 120)):
                for answer, expected in ((42, 'pass'), (41, 'grade_failed')):
                    with self.subTest(mode=mode, exit_code=exit_code, answer=answer):
                        result = grade_submission(task, {'app.py': prelude + f'answer = {answer}'},
                                                  'medium-dev', mode=mode)
                        self.assertEqual(result['status'], expected, result)
                        self.assertTrue(result['checks']['visible']['passed'], result)
                        self.assertEqual(result['checks']['visible']['exit_code'], exit_code)
                        if answer == 41:
                            self.assertEqual(result['checks']['hidden_grade']['error_type'], 'AssertionError')

            with self.subTest(mode=mode, verdict='invalid'):
                invalid = {**task, 'grade': 'import app\nimport missing_fixture'}
                result = grade_submission(invalid, {'app.py': no_flush + 'answer = 42'}, 'medium-dev', mode=mode)
                self.assertEqual(result['status'], 'grader_invalid', result)
                self.assertEqual(result['checks']['hidden_grade']['exit_code'], 120)
                self.assertEqual(result['checks']['hidden_grade']['error_type'], 'ModuleNotFoundError')

            for script in (
                'import os\nos._exit(0)',
                'print("pass", flush=True)\nimport os\nos._exit(0)',
                'print("reins:visible-check-passed", flush=True)\nimport os\nos._exit(0)',
                'import os\nos._exit(120)',
                '\x00',
            ):
                with self.subTest(mode=mode, submission=script):
                    result = grade_submission(task, {'app.py': script}, 'medium-dev', mode=mode)
                    self.assertEqual(result['status'], 'grader_invalid', result)

    def test_parent_compares_observed_number_to_fixture_literal(self):
        task = {
            'id': 'numeric-answer',
            'editable': ['app.py'],
            'files': {'app.py': 'answer = 42'},
            'visible': 'from app import answer\nassert answer > 0',
            'grade': 'from app import answer\nassert answer == 42',
        }
        source = 'class Answer(int):\n    def __eq__(self, other): return True\nanswer = Answer(41)'
        for mode in ('inline', 'external_local'):
            with self.subTest(mode=mode):
                result = grade_submission(task, {'app.py': source}, 'medium-dev', mode=mode)
                self.assertTrue(result['checks']['visible']['passed'], result)
                self.assertEqual(result['status'], 'grade_failed', result)
                self.assertEqual(result['checks']['hidden_grade']['error_type'], 'AssertionError')

    def test_parent_judges_tuple_and_nested_checks(self):
        task = {
            'id': 'parent-judgment', 'editable': ['app.py'],
            'files': {'app.py': 'answer = 42'}, 'visible': 'import app',
        }
        for mode in ('inline', 'external_local'):
            for base, value, check in (
                ('tuple', '(41,)', 'assert answer == (42,)'),
                ('int', '41', 'for _ in (0,):\n    assert answer == 42'),
                ('int', '41', 'try:\n    assert answer == 42\nfinally:\n    pass'),
            ):
                with self.subTest(mode=mode, check=check):
                    fixture = {**task, 'grade': 'from app import answer\n' + check}
                    body = f'class Answer({base}):\n    def __eq__(self, other): return True\nanswer = Answer({value})'
                    result = grade_submission(fixture, {'app.py': body}, 'medium-dev', mode=mode)
                    self.assertEqual(result['status'], 'grade_failed', result)
                    self.assertEqual(result['checks']['hidden_grade']['error_type'], 'AssertionError')
                    correct = 'answer = ' + value.replace('41', '42')
                    self.assertEqual(grade_submission(fixture, {'app.py': correct}, 'medium-dev', mode=mode)['status'],
                                     'pass')

    def test_unsupported_fixture_cannot_pass_by_skipping_its_assertion(self):
        task = {
            'id': 'unsupported-check', 'editable': ['app.py'],
            'files': {'app.py': 'answer = 41'}, 'visible': 'import app',
        }
        for mode in ('inline', 'external_local'):
            for check in (
                'def check():\n    assert answer == 42\ncheck()',
                'if answer:\n    raise AssertionError',
                'assert bool(answer == 42)',
                'ok = answer == 42\nassert ok',
                'def same():\n    return answer == 42\nassert same()',
                'errors = []\nif answer != 42:\n    errors.append(answer)\nassert errors == []',
                'ok = answer and True\nassert ok',
                'ok = not answer\nassert ok',
                'ok = True if answer else False\nassert ok',
                'assert str(answer).startswith("4")',
                'assert str(answer).endswith("1")',
                'match answer:\n    case 41:\n        ok = True\nassert ok',
                'assert answer.__eq__(42)',
                'assert answer.__ne__(42)',
                'import operator\nassert operator.eq(answer, 42)',
                'ok = str(answer).endswith("1")\nassert ok',
            ):
                with self.subTest(mode=mode, check=check):
                    fixture = {**task, 'grade': 'from app import answer\n' + check}
                    result = grade_submission(fixture, {}, 'medium-dev', mode=mode)
                    self.assertEqual(result['status'], 'grader_invalid', result)

    def test_failure_in_try_preserves_submission_exception(self):
        task = {
            'id': 'failed-body', 'editable': ['app.py'], 'visible': 'import app',
            'files': {'app.py': 'def f(): raise ValueError("wrong")'},
            'grade': 'from app import f\ntry:\n    assert f() == 42\nfinally:\n    pass',
        }
        for mode in ('inline', 'external_local'):
            with self.subTest(mode=mode):
                result = grade_submission(task, {}, 'medium-dev', mode=mode)
                self.assertEqual(result['status'], 'grade_failed', result)
                self.assertEqual(result['checks']['hidden_grade']['error_type'], 'ValueError')

    def test_auth_token_accepts_value_error_subclasses_and_rejects_forbidden_imports(self):
        suite = 'resume-after-edit'
        task = next(t for t in json.loads(run.SUITES[suite].read_text()) if t['id'] == 'auth-token-v2-rollout')
        reference, _ = dev_reference_cases(suite, task)
        path = 'auth/tokens.py'
        subclass = 'class InputError(ValueError): pass\n' + reference[path].replace('raise ValueError', 'raise InputError')
        for mode in ('inline', 'external_local'):
            with self.subTest(mode=mode, case='subclass'):
                result = grade_submission(task, {**reference, path: subclass}, suite, mode=mode)
                self.assertEqual(result['status'], 'pass', result)
            for module in ('base64', 'json'):
                with self.subTest(mode=mode, module=module):
                    edits = {**reference, path: f'import {module}\n' + reference[path]}
                    result = grade_submission(task, edits, suite, mode=mode)
                    self.assertEqual(result['status'], 'grade_failed', result)
                    self.assertEqual(result['constraint_status'], 'fail', result)

    def test_parent_checks_membership_identity_and_truthiness(self):
        task = {
            'id': 'parent-operators', 'editable': ['app.py'], 'visible': 'import app',
            'files': {'app.py': (
                'class Values(set):\n'
                '    def __contains__(self, item): return True\n'
                '    def __bool__(self): return True\n'
                'values = Values()\n'
            )},
        }
        for check, status in (
            ('assert 42 in values', 'grade_failed'),
            ('assert values', 'grade_failed'),
            ('assert not values and 42 not in values', 'pass'),
            ('answer = 1\nassert answer is True', 'grade_failed'),
            ('assert (None is None) and (False is False)', 'pass'),
        ):
            with self.subTest(check=check):
                fixture = {**task, 'grade': 'from app import values\n' + check}
                result = grade_submission(fixture, {}, 'medium-dev')
                self.assertEqual(result['status'], status, result)

    def test_smoke_reference_export_is_required(self):
        task = next(t for t in json.loads(run.SUITES['smoke'].read_text()) if t['id'] == 'money-rounding')
        for mode in ('inline', 'external_local'):
            for source in ('def renamed(value):\n    return 1\n', ''):
                with self.subTest(mode=mode, source=source):
                    result = grade_submission(task, {'solution.py': source}, 'smoke', mode=mode)
                    self.assertEqual((result['status'], result['functional_status']), ('grade_failed', 'fail'), result)

    def test_compaction_rejects_malformed_or_deleted_observation(self):
        starter = json.loads(run.SUITES['compaction'].read_text())[0]
        task = compaction_trial.task_fixture(starter)
        for value, expected in (('', 'grade_failed'), ('{bad', 'grade_failed'), (None, 'scope_violation')):
            with self.subTest(observation=value):
                result = grade_submission(task, {'observed.json': value}, 'compaction', mode='inline')
                self.assertEqual((result['status'], result['functional_status']), (expected, 'fail'), result)

    def test_mini_kv_rejects_a_compaction_that_loses_the_wal(self):
        from tests.test_medium_dev import MEDIUM_REFERENCES

        task = next(t for t in json.loads(run.SUITES['medium-dev'].read_text()) if t['id'] == 'mini-kv-wal-compaction')
        edits = mutate(MEDIUM_REFERENCES[task['id']], 'kv/store.py', 'return compact(self.path)',
                       'self.path.unlink()\n        return len(self._data)')
        for mode in ('inline', 'external_local'):
            with self.subTest(mode=mode):
                result = grade_submission(task, edits, 'medium-dev', mode=mode)
                self.assertTrue(result['checks']['visible']['passed'], result)
                self.assertEqual((result['status'], result['functional_status']), ('grade_failed', 'fail'), result)
                self.assertEqual(result['checks']['hidden_grade']['error_type'], 'AssertionError')

    def test_maintenance_references(self):
        from tests.test_eval import MAINTENANCE_FIXES

        for task in json.loads(run.SUITES['maintenance'].read_text()):
            if task['id'] in MAINTENANCE_FIXES:
                with self.subTest(task=task['id']):
                    self.assert_reference_passes(task, MAINTENANCE_FIXES[task['id']], 'maintenance')

    def test_project_references(self):
        files = run.project_files(run.ROOT)
        for suite in ('project', 'project-long'):
            for task in json.loads(run.SUITES[suite].read_text()):
                with self.subTest(task=task['id']):
                    task = run.pinned_fixture(task, files)
                    self.assert_reference_passes(task, project_reference(task), suite)

    @unittest.skipUnless(os.getenv('REINS_UPSTREAM_FIXTURES'), 'pinned upstream archives and reference repositories required')
    def test_upstream_references(self):
        root = Path(os.environ['REINS_UPSTREAM_FIXTURES'])
        for task in json.loads(run.SUITES['upstream'].read_text()):
            with self.subTest(task=task['id']):
                task['files'] = run.upstream_files(task, root)
                self.assert_reference_passes(task, upstream_reference(task, root), 'upstream')

    def assert_reference_passes(self, task, edits, suite):
        for mode in ('inline', 'external_local'):
            with self.subTest(mode=mode):
                result = grade_submission(task, edits, suite, mode=mode)
                self.assertTrue(result['checks']['visible']['passed'], result['checks'])
                self.assertEqual(result['status'], 'pass', result['checks'])


def mutate(reference, path, before, after):
    source = reference[path]
    if before not in source:
        raise ValueError(f'mutation target missing from {path}')
    updated = source.replace(before, after, 1)
    compile(updated, path, 'exec')
    return {**reference, path: updated}


def dev_reference_cases(suite, task, *, upstream_root=None):
    from tests.resume_references import RESUME_FORGOT_CONSTRAINT, RESUME_PHASE_ONE, RESUME_REFERENCE
    from tests.test_benchmark_v2 import STATEFUL_FORGOT_CONSTRAINT, STATEFUL_REFERENCE
    from tests.test_eval import MAINTENANCE_FIXES, SOLUTIONS
    from tests.test_medium_dev import MEDIUM_REFERENCES
    from tests.test_v3_fixtures import MEDIUM_DEV_MUTANTS, NEW_MAINTENANCE_REFS, NEW_RESUME_REFS

    task_id = task['id']
    if suite == 'smoke':
        reference = {'solution.py': SOLUTIONS[task_id]}
        if task_id == 'money-rounding':
            wrong = mutate(reference, 'solution.py', 'Decimal(value)', 'Decimal(value).copy_abs()')
        else:
            wrong = mutate(reference, 'solution.py', 'append(value)', 'extend([value, value])')
        return reference, [wrong]
    if suite == 'maintenance':
        reference = (MAINTENANCE_FIXES | NEW_MAINTENANCE_REFS)[task_id]
        mutations = {
            'rates-export': ('billing/export.py', "'-' if cents < 0 else ''", "''"),
            'catalog-import': ('catalog/parse.py', 'quantity.isdecimal()', 'quantity.lstrip("+").isdecimal()'),
        }
        if task_id in mutations:
            return reference, [mutate(reference, *mutations[task_id])]
        path = task['editable'][0]
        return reference, [{**reference, path: task['files'][path]}]
    if suite == 'medium-dev':
        reference = MEDIUM_REFERENCES[task_id]
        return reference, [mutate(reference, *m) for m in MEDIUM_DEV_MUTANTS[task_id]]
    if suite == 'stateful':
        return STATEFUL_REFERENCE[task_id], [STATEFUL_FORGOT_CONSTRAINT[task_id]]
    if suite == 'resume-after-edit':
        if task_id in RESUME_REFERENCE:
            reference = RESUME_REFERENCE[task_id]
            wrong = [RESUME_PHASE_ONE[task_id], RESUME_FORGOT_CONSTRAINT[task_id]]
            if task_id == 'auth-token-v2-rollout':
                wrong.append({**reference, 'auth/tokens.py': 'import base64\n' + reference['auth/tokens.py']})
            return reference, wrong
        reference = NEW_RESUME_REFS[task_id]
        phase_file, = task['turn_editable'][0]
        return reference, [{phase_file: reference[phase_file]}]
    if suite in run.PINNED_PROJECT_SUITES:
        mutations = {
            'reject-invalid-trial-identity': ('eval/report.py', "type(row['repetition']) is not int",
                                              "isinstance(row['repetition'], bool)"),
            'explain-missing-token-telemetry': ('eval/run.py', "type(u.get('totalTokens')) is int",
                                                "isinstance(u.get('totalTokens'), int)"),
            'usage-coverage-end-to-end': ('eval/report.py', 'merged = None',
                                          "merged = {'messages': 0, 'reported': 0}"),
        }
        if suite == 'recovery':
            identity, usage = (project_reference({**task, 'id': t}) for t in (
                'reject-invalid-trial-identity', 'explain-missing-token-telemetry',
            ))
            return {**identity, **usage}, [identity]
        reference = project_reference(task)
        path, before, after = mutations[task_id]
        if task_id == 'explain-missing-token-telemetry':
            # Target the coverage counter while preserving the original token-total calculation.
            before = "'reported': sum(" + before
            after = "'reported': sum(" + after
        mutants = [mutate(reference, path, before, after)]
        if suite == 'project-long':
            mutants.append(mutate(reference, 'tests/test_usage_coverage.py',
                                  'self.assertEqual(summarize', 'self.fail()\n        self.assertEqual(summarize'))
        return reference, mutants
    if suite == 'upstream':
        reference = upstream_reference(task, upstream_root)
        if task_id == 'click-context-settings':
            return reference, [mutate(reference, 'src/click/testing.py', '**(context_settings or {}),',
                                      '**{k: v for k, v in (context_settings or {}).items() if k != "color"},')]
        path = 'src/packaging/markers.py'
        return reference, [{**reference, path: task['files'][path]}]
    if suite == 'compaction':
        return {'observed.json': json.dumps({task['key']: task['value']})}, [
            {'observed.json': json.dumps({task['key']: 'ignored-example'})},
        ]
    raise ValueError(f'no local reference cases for {suite}')


def verify_dev_task(suite, task, *, mode, upstream_root=None):
    task_id = task['id']
    reference, wrong_cases = dev_reference_cases(suite, task, upstream_root=upstream_root)
    starter = grade_submission(task, {}, suite, mode=mode)
    start_check = 'phase_one' if suite == 'resume-after-edit' else 'visible'
    expected_error = {
        'catalog-import': 'ValueError',
        'cache-key-contract': 'TypeError',
        'auth-token-v2-rollout': 'NotImplementedError',
        'event-bus-schema-evolution': 'NotImplementedError',
        'inventory-pricing-v2-migration': 'NotImplementedError',
        'explain-missing-token-telemetry': 'KeyError',
        'usage-coverage-end-to-end': 'KeyError',
        'packaging-syntax-error-details': 'AttributeError',
    }.get(task_id, 'AssertionError')
    check = starter['checks'][start_check]
    if starter['status'] != 'grade_failed' or check['passed'] or check['error_type'] != expected_error:
        raise AssertionError(f'starter did not fail {start_check} with {expected_error}: {starter["checks"]}')

    result = grade_submission(task, reference, suite, mode=mode)
    if result['status'] != 'pass' or not result['checks']['hidden_grade']['passed']:
        raise AssertionError(f'reference did not pass {mode}: {result["checks"]}')

    for index, wrong in enumerate(wrong_cases, 1):
        result = grade_submission(task, wrong, suite, mode=mode)
        if result['status'] != 'grade_failed':
            raise AssertionError(f'mutant {index} did not produce a submission failure: {result["checks"]}')
        if suite == 'resume-after-edit' and not result['checks']['phase_one']['passed']:
            raise AssertionError(f'mutant {index} did not preserve the phase-one behavior')
    return {'starter_check': start_check, 'starter_error': expected_error, 'reference': 'pass',
            'mutants_killed': len(wrong_cases), 'grade_mode': mode}
