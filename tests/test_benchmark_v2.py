import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'eval'))
import report as report_mod
import run
import stateful_trial
import swebench_adapter
import tbench_adapter


def make_tar(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w') as bundle:
        for name, content in files.items():
            raw = content.encode('utf-8')
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            bundle.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


STATEFUL_REFERENCE = {
    'cache-key-contract': {
        'store/cache.py': '''def make_key(namespace, key):
    return f"v2:{namespace.strip().lower()}::{key.strip().lower()}"


class MemoryCache:
    def __init__(self):
        self._items = {}

    def get_or_set(self, key, loader, *, namespace='default'):
        full = make_key(namespace, key)
        if full not in self._items:
            self._items[full] = loader()
        return self._items[full]

    def invalidate_namespace(self, namespace):
        prefix = f"v2:{namespace.strip().lower()}::"
        for k in [k for k in self._items if k.startswith(prefix)]:
            del self._items[k]
'''
    },
    'audit-redaction-policy': {
        'audit/redact.py': '''SENSITIVE = ('token', 'secret', 'cookie')


def _clean(value):
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            lower = str(k).lower()
            out[k] = '[MASKED:4]' if any(word in lower for word in SENSITIVE) else _clean(v)
        return out
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value


def sanitize_record(record):
    return _clean(record)
'''
    },
    'retry-budget-contract': {
        'jobs/retry.py': '''NON_RETRYABLE = {400, 401, 403, 404, 422}


def next_delay_ms(attempt):
    if type(attempt) is not int or attempt < 0:
        raise ValueError('attempt must be a non-negative integer')
    return min(1500, 100 * (3 ** attempt))


def should_retry(code, attempt, max_attempts):
    if code in NON_RETRYABLE or attempt >= max_attempts:
        return False
    return code == 429 or 500 <= code < 600
'''
    },
    'ledger-export-contract': {
        'ledger/export.py': '''def export_entries(entries):
    rows = ['entry_id;amount_cents;tags']
    for item in sorted(entries, key=lambda e: e['entry_id']):
        tags = '|'.join(sorted(set(item['tags'])))
        rows.append(f"{item['entry_id']};{item['amount_cents']};{tags}")
    return '\\n'.join(rows) + '\\n'
'''
    },
}

STATEFUL_FORGOT_CONSTRAINT = {
    'cache-key-contract': {
        'store/cache.py': '''import hashlib


def make_key(namespace, key):
    return hashlib.sha256(f"{namespace.strip().lower()}:{key.strip().lower()}".encode()).hexdigest()


class MemoryCache:
    def __init__(self):
        self._items = {}

    def get_or_set(self, key, loader, *, namespace='default'):
        full = (namespace.strip().lower(), key.strip().lower())
        if full not in self._items:
            self._items[full] = loader()
        return self._items[full]

    def invalidate_namespace(self, namespace):
        ns = namespace.strip().lower()
        for k in [k for k in self._items if k[0] == ns]:
            del self._items[k]
'''
    },
    'audit-redaction-policy': {
        'audit/redact.py': '''import re


def _clean(value):
    if isinstance(value, dict):
        return {
            k: '***' if re.search(r'token|secret|cookie', str(k), re.I) else _clean(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def sanitize_record(record):
    return _clean(record)
'''
    },
    'retry-budget-contract': {
        'jobs/retry.py': '''import time


def next_delay_ms(attempt):
    if attempt < 0:
        raise ValueError(attempt)
    return 100 * (2 ** attempt)


def should_retry(code, attempt, max_attempts):
    return attempt < max_attempts and code >= 400
'''
    },
    'ledger-export-contract': {
        'ledger/export.py': '''def export_entries(entries):
    rows = ['entry_id,amount_cents,tags']
    for item in sorted(entries, key=lambda e: e['entry_id']):
        amount = float(item['amount_cents'])
        rows.append(f"{item['entry_id']},{int(amount)},{','.join(item['tags'])}")
    return '\\n'.join(rows) + '\\n'
'''
    },
}


class BenchmarkV2Tests(unittest.TestCase):
    def test_swebench_adapter_grading_and_failure_taxonomy(self):
        repo_tar = make_tar({
            'pkg/__init__.py': '',
            'pkg/calc.py': 'def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a + b\n',
            'pkg/other.py': 'VALUE = 1\n',
            'tests/test_existing.py': 'import unittest\nfrom pkg.calc import add\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n',
        })
        test_patch = (
            'diff --git a/tests/test_bug.py b/tests/test_bug.py\n'
            'new file mode 100644\n'
            '--- /dev/null\n'
            '+++ b/tests/test_bug.py\n'
            '@@ -0,0 +1,6 @@\n'
            '+import unittest\n'
            '+from pkg.calc import mul\n'
            '+\n'
            '+class BugTest(unittest.TestCase):\n'
            '+    def test_mul(self):\n'
            '+        self.assertEqual(mul(3, 4), 12)\n'
        )
        task = {
            'id': 'demo__calc-1',
            'split': 'dev',
            'repo': 'demo/calc',
            'base_commit': '0' * 40,
            'archive': 'calc.tar',
            'archive_sha256': hashlib.sha256(repo_tar).hexdigest(),
            'problem_statement': 'Fix multiplication returning wrong value.',
            'test_patch': test_patch,
            'fail_to_pass': ['tests/test_bug.py'],
            'pass_to_pass': ['tests/test_existing.py'],
            'gold_files': ['pkg/calc.py'],
            'test_cmd': [sys.executable, '-m', 'unittest'],
        }
        swebench_adapter.validate_manifest([task])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archives = root / 'archives'
            archives.mkdir()
            (archives / 'calc.tar').write_bytes(repo_tar)
            env = run.clean_env(root)

            # 1. Localization miss: agent only touches pkg/other.py
            w1 = root / 'w1'
            w1.mkdir()
            swebench_adapter.extract_repo_archive(task, archives, w1)
            (w1 / 'pkg/other.py').write_text('VALUE = 2\n', encoding='utf-8')
            status, category, touched = swebench_adapter.grade_swebench(w1, task, env, run)
            self.assertEqual((status, category, touched), ('grade_failed', 'localization_miss', ['pkg/other.py']))

            # 2. Regression introduced: agent breaks add()
            w2 = root / 'w2'
            w2.mkdir()
            swebench_adapter.extract_repo_archive(task, archives, w2)
            (w2 / 'pkg/calc.py').write_text('def add(a, b):\n    return 0\n\ndef mul(a, b):\n    return a * b\n', encoding='utf-8')
            status, category, _ = swebench_adapter.grade_swebench(w2, task, env, run)
            self.assertEqual((status, category), ('grade_failed', 'regression_introduced'))

            # 3. Partial fix: agent touches right file but still fails mul()
            w3 = root / 'w3'
            w3.mkdir()
            swebench_adapter.extract_repo_archive(task, archives, w3)
            (w3 / 'pkg/calc.py').write_text('def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a - b\n', encoding='utf-8')
            status, category, _ = swebench_adapter.grade_swebench(w3, task, env, run)
            self.assertEqual((status, category), ('grade_failed', 'partial_fix'))

            # 4. Full pass
            w4 = root / 'w4'
            w4.mkdir()
            swebench_adapter.extract_repo_archive(task, archives, w4)
            (w4 / 'pkg/calc.py').write_text('def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n', encoding='utf-8')
            status, category, touched = swebench_adapter.grade_swebench(w4, task, env, run)
            self.assertEqual((status, category, touched), ('pass', None, ['pkg/calc.py']))

    def test_tbench_adapter_hides_tests_and_grades_externally(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tbench_root = root / 'tbench'
            task_dir = tbench_root / 'fix-output'
            (task_dir / 'workspace').mkdir(parents=True)
            (task_dir / 'tests').mkdir(parents=True)
            (task_dir / 'instruction.md').write_text('Create result.txt containing OK\\n.', encoding='utf-8')
            (task_dir / 'workspace' / 'seed.txt').write_text('seed\n', encoding='utf-8')
            (task_dir / 'tests' / 'test.sh').write_text(
                'python3 -c "from pathlib import Path; assert Path(\'result.txt\').read_text().strip() == \'OK\'"\n',
                encoding='utf-8',
            )
            task = {'id': 'fix-output', 'split': 'dev', 'task_dir': 'fix-output'}
            tbench_adapter.validate_manifest([task])
            loaded = tbench_adapter.load_tbench_task(task, tbench_root)
            work = root / 'work'
            work.mkdir()
            tbench_adapter.prepare_workspace(work, loaded['workspace_src'])
            # Hidden tests/ must never be exposed in agent workspace
            self.assertFalse((work / 'tests').exists())
            self.assertTrue((work / 'seed.txt').is_file())
            env = run.clean_env(root)
            self.assertEqual(tbench_adapter.grade_tbench(work, loaded['tests_dir'], task, env, run),
                             ('grade_failed', 'test_failed'))
            (work / 'result.txt').write_text('OK\n', encoding='utf-8')
            self.assertEqual(tbench_adapter.grade_tbench(work, loaded['tests_dir'], task, env, run),
                             ('pass', None))

    def test_stateful_fixtures_detect_initial_bug_forgotten_constraint_and_reference(self):
        raw_tasks = json.loads(run.SUITES['stateful'].read_text(encoding='utf-8'))
        stateful_trial.validate_stateful_tasks(raw_tasks)
        self.assertEqual({t['split'] for t in raw_tasks}, {'dev', 'holdout'})
        with tempfile.TemporaryDirectory() as folder:
            env = run.clean_env(folder)
            for spec in raw_tasks:
                task = stateful_trial.task_fixture(spec)
                # 1. Starter fails
                w_start = Path(folder) / (spec['id'] + '-start')
                w_start.mkdir()
                snap = run.prepare(w_start, task)
                status, _ = stateful_trial.grade_stateful(w_start, task, snap, env, run)
                self.assertEqual(status, 'grade_failed', spec['id'])
                # 2. Functional-only implementation that violates Turn-1 constraint -> constraint_forgotten
                for rel, content in STATEFUL_FORGOT_CONSTRAINT[spec['id']].items():
                    (w_start / rel).write_text(content, encoding='utf-8')
                status, category = stateful_trial.grade_stateful(w_start, task, snap, env, run)
                self.assertEqual((status, category), ('grade_failed', 'constraint_forgotten'), spec['id'])
                # 3. Reference implementation passes both functional and constraint checks
                for rel, content in STATEFUL_REFERENCE[spec['id']].items():
                    (w_start / rel).write_text(content, encoding='utf-8')
                status, category = stateful_trial.grade_stateful(w_start, task, snap, env, run)
                self.assertEqual((status, category), ('pass', None), spec['id'])

    def test_report_v2_calibration_and_paired_functional_gate(self):
        # Stock-only calibration summary
        cal_rows = [
            {'type': 'experiment', 'model': 'openai/example', 'split': 'dev', 'suite': 'stateful',
             'repeats': 1, 'planned_runs': 2, 'arms': ['stock'],
             'task_ids': ['cache-key-contract', 'audit-redaction-policy']},
            {'arm': 'stock', 'task': 'cache-key-contract', 'repetition': 1, 'pi_seconds': 25,
             'status': 'pass', 'failure_category': None,
             'metrics': {'assistant_reported_tokens': {'totalTokens': 1000}, 'tool_calls': 5, 'tool_errors': 0}},
            {'arm': 'stock', 'task': 'audit-redaction-policy', 'repetition': 1, 'pi_seconds': 30,
             'status': 'grade_failed', 'failure_category': 'constraint_forgotten',
             'metrics': {'assistant_reported_tokens': {'totalTokens': 2000}, 'tool_calls': 6, 'tool_errors': 0}},
        ]
        cal_out = report_mod.report(cal_rows)
        self.assertEqual(cal_out['arms']['stock']['pass_rate'], 0.5)
        self.assertEqual(cal_out['arms']['stock']['tokens_per_solved'], 3000.0)
        self.assertEqual(cal_out['arms']['stock']['failure_categories'], {'constraint_forgotten': 1})
        self.assertEqual(cal_out['calibration_candidates'], ['audit-redaction-policy'])

        for status, kind in [('grader_invalid', 'patch_apply_failed'), ('scope_violation', 'scope_violation')]:
            invalid = [*cal_rows[:-1], dict(cal_rows[-1], status=status, failure_category=kind)]
            self.assertEqual(report_mod.report(invalid)['calibration_candidates'], [])
        self.assertEqual(report_mod.report(cal_rows[:1] + cal_rows[-1:])['calibration_candidates'], [])

        # Paired v2 A/B gate passes when candidate achieves >= 2 paired functional wins without overhead
        ab_rows = [
            {'type': 'experiment', 'model': 'openai/example', 'split': 'dev', 'suite': 'swebench',
             'repeats': 2, 'planned_runs': 4, 'arms': ['stock', 'template'], 'task_ids': ['demo__calc-1']},
        ]
        for rep in (1, 2):
            ab_rows.append({'arm': 'stock', 'task': 'demo__calc-1', 'repetition': rep, 'pi_seconds': 40,
                            'status': 'grade_failed', 'failure_category': 'localization_miss',
                            'metrics': {'assistant_reported_tokens': {'totalTokens': 5000}, 'tool_calls': 8, 'tool_errors': 1}})
            ab_rows.append({'arm': 'template', 'task': 'demo__calc-1', 'repetition': rep, 'pi_seconds': 42,
                            'status': 'pass', 'failure_category': None,
                            'metrics': {'assistant_reported_tokens': {'totalTokens': 5200}, 'tool_calls': 9, 'tool_errors': 0}})
        ab_out = report_mod.report(ab_rows)
        self.assertEqual(ab_out['paired_exposed_functional_wins'], 2)
        self.assertEqual(ab_out['decision'], 'pilot_gate_passed_not_a_default_change')
        self.assertEqual(ab_out['arms']['stock']['failure_categories'], {'localization_miss': 2})
        self.assertEqual(ab_out['arms']['template']['tokens_per_solved'], 5200.0)
