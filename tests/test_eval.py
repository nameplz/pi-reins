import hashlib
import io
import json
from pathlib import Path
import tarfile
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'eval'))
import run
import workspace


SOLUTIONS = {
    'money-rounding': '''from decimal import Decimal, ROUND_HALF_UP
def cents(value):
    return int((Decimal(value) * 100).to_integral_value(rounding=ROUND_HALF_UP))
''',
    'stable-groups': '''def group_pairs(pairs):
    grouped = {}
    for key, value in pairs:
        grouped.setdefault(key, []).append(value)
    return grouped
''',
    'chunk-iterator': '''from itertools import islice
def chunks(items, size):
    if size <= 0:
        raise ValueError(size)
    iterator = iter(items)
    while chunk := list(islice(iterator, size)):
        yield chunk
''',
    'config-layers': '''from copy import deepcopy
def merge_config(defaults, overrides):
    out = deepcopy(defaults)
    for key, value in overrides.items():
        old = out.get(key)
        out[key] = merge_config(old, value) if isinstance(old, dict) and isinstance(value, dict) else deepcopy(value)
    return out
''',
}


def stream(*records):
    return b''.join(json.dumps(record, ensure_ascii=False).encode() + b'\n' for record in records)


MAINTENANCE_FIXES = {
    'rates-export': {
        'billing/rates.py': '''from decimal import Decimal, ROUND_HALF_UP
def total_cents(lines):
    total = sum(q * Decimal(r) for q, r in lines)
    return int(Decimal(total * 100).to_integral_value(rounding=ROUND_HALF_UP))
''',
        'billing/export.py': '''from billing.rates import total_cents
def render_total(lines):
    cents = total_cents(lines)
    n = abs(cents)
    return ('-' if cents < 0 else '') + f'{n // 100}.{n % 100:02d}'
''',
    },
    'catalog-import': {
        'catalog/parse.py': '''import csv
from io import StringIO

def parse(text):
    rows = csv.reader(StringIO(text), strict=True)
    try:
        if next(rows, None) != ['sku', 'quantity']:
            raise ValueError('unexpected header')
        for row in rows:
            if not row:
                continue
            if len(row) != 2:
                raise ValueError('expected two columns')
            sku, quantity = map(str.strip, row)
            if not sku or not (quantity.isascii() and quantity.isdecimal()):
                raise ValueError('invalid SKU or quantity')
            yield sku, int(quantity)
    except csv.Error as exc:
        raise ValueError('invalid CSV') from exc
''',
        'catalog/service.py': '''from catalog.parse import parse

def quantities(text):
    out = {}
    for sku, count in parse(text):
        out[sku] = out.get(sku, 0) + count
    return out
''',
    },
    'schedule-window': {
        'booking/windows.py': '''def busy(entries):
    result = []
    for start, end in sorted(entries):
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result
''',
        'booking/calendar.py': '''from booking.windows import busy

def free_minutes(entries, start, end):
    if end < start:
        raise ValueError('inverted window')
    return end - start - sum(max(0, min(b, end) - max(a, start)) for a, b in busy(entries))
''',
    },
    'reading-progress': {
        'reading/progress.py': '''def totals(entries):
    best = {}
    for reader, book, page in entries:
        if page < 0:
            raise ValueError('negative page')
        best[reader, book] = max(best.get((reader, book), 0), page)
    result = {}
    for (reader, book), page in best.items():
        result[reader] = result.get(reader, 0) + page
    return result
''',
        'reading/export.py': '''import csv
from io import StringIO
from reading.progress import totals

def render(entries):
    buffer = StringIO(newline='')
    writer = csv.writer(buffer, lineterminator=chr(10))
    writer.writerow(('reader', 'pages'))
    writer.writerows(sorted(totals(entries).items()))
    return buffer.getvalue()
''',
    },
}


class EvalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = json.loads(run.TASKS.read_text())
        cls.maintenance = json.loads(run.SUITES['maintenance'].read_text())

    def test_jsonl_uses_lf_not_unicode_separators(self):
        data = stream({'type': 'session', 'message': 'a\u2028b\u2029c'})
        self.assertEqual(list(run.events(data))[0]['message'], 'a\u2028b\u2029c')
        with self.assertRaises(ValueError):
            list(run.events(data[:-1]))
        with self.assertRaises(ValueError):
            list(run.events(b'[]\n'))

    def test_metrics_use_final_messages_and_exact_check_calls(self):
        usage = {'input': 8, 'output': 2, 'cacheRead': 0, 'cacheWrite': 0, 'totalTokens': 10}
        final = {'role': 'assistant', 'usage': usage, 'stopReason': 'stop'}
        data = stream({'type': 'session'}, {'type': 'message_update', 'usage': usage},
                      {'type': 'tool_execution_start', 'toolCallId': 'a', 'toolName': 'bash',
                       'args': {'command': 'python3 check.py'}},
                      {'type': 'tool_execution_end', 'toolCallId': 'a', 'isError': False},
                      {'type': 'message_end', 'message': final},
                      {'type': 'agent_end', 'messages': [final]}, {'type': 'agent_settled', 'aborted': False})
        summary = run.summarize(data)
        self.assertTrue(summary['complete'])
        self.assertEqual(summary['assistant_reported_tokens'], usage)
        self.assertEqual(summary['tool_calls'], 1)
        self.assertEqual(summary['visible_check_non_error_exact'], 1)

    def test_retried_provider_error_does_not_discard_usage_or_hide_missing_success_usage(self):
        usage = {'input': 8, 'output': 2, 'cacheRead': 0, 'cacheWrite': 0, 'totalTokens': 10}
        final = {'role': 'assistant', 'usage': usage, 'stopReason': 'stop'}
        error = {'role': 'assistant', 'usage': dict.fromkeys(usage, 0), 'stopReason': 'error'}
        for retried, end_usage, expected, gaps in ((True, usage, 10, 1), (False, usage, None, 0), (True, {}, None, 1)):
            records = [{'type': 'session'}, {'type': 'message_end', 'message': error}]
            if retried:
                records.append({'type': 'auto_retry_start'})
            records.extend([{'type': 'message_end', 'message': dict(final, usage=end_usage)},
                            {'type': 'agent_settled', 'aborted': False}])
            summary = run.summarize(stream(*records))
            self.assertEqual(summary['assistant_reported_tokens']['totalTokens'], expected)
            self.assertEqual(summary['unmetered_assistant_retries'], gaps)

    def test_missing_usage_and_failed_completion_are_not_success(self):
        for stop, aborted in [('toolUse', False), ('error', False), ('stop', True)]:
            data = stream({'type': 'session'},
                          {'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': stop}},
                          {'type': 'agent_settled', 'aborted': aborted})
            self.assertFalse(run.summarize(data)['complete'])
            self.assertIsNone(run.summarize(data)['assistant_reported_tokens']['totalTokens'])

    def test_each_fixture_rejects_starting_bug_and_accepts_reference_fix(self):
        self.assertEqual({t['split'] for t in self.tasks}, {'dev', 'holdout'})
        for task in self.tasks:
            with self.subTest(task=task['id']), tempfile.TemporaryDirectory() as folder:
                work = Path(folder)
                env = run.clean_env(work)
                snapshot = run.prepare(work, task)
                before = workspace.snapshot_workspace(work)
                self.assertEqual(run.grade_v3(work, task, snapshot, before, env)['status'], 'grade_failed')
                solution = work / 'solution.py'
                solution.write_text(SOLUTIONS[task['id']])
                self.assertEqual(run.grade_v3(work, task, snapshot, before, env)['status'], 'pass')
                solution.write_text('raise SystemExit(0)\n')
                self.assertEqual(run.grade_v3(work, task, snapshot, before, env)['status'], 'grade_failed')
                (work / 'check.py').write_text('pass\n')
                self.assertEqual(run.grade_v3(work, task, snapshot, before, env)['status'], 'scope_violation')

    def test_multifile_fixture_grading_and_scope(self):
        task = self.maintenance[0]
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            env = run.clean_env(work)
            snapshot = run.prepare(work, task)
            before = workspace.snapshot_workspace(work)
            rates, export = work / 'billing/rates.py', work / 'billing/export.py'
            rates.write_text(MAINTENANCE_FIXES['rates-export']['billing/rates.py'])
            self.assertEqual(run.grade_v3(work, task, snapshot, before, env)['status'], 'grade_failed')
            export.write_text(MAINTENANCE_FIXES['rates-export']['billing/export.py'])
            self.assertEqual(run.grade_v3(work, task, snapshot, before, env)['status'], 'pass')
            (work / 'extra').mkdir()
            self.assertEqual(run.grade_v3(work, task, snapshot, before, env)['status'], 'scope_violation')
            (work / 'extra').rmdir()
            rates.unlink()
            rates.symlink_to(export)
            result = run.grade_v3(work, task, snapshot, before, env)
            self.assertEqual((result['status'], result['scope_status']), ('ungradable', 'violation'))

    def test_grader_rechecks_scope_after_importing_submitted_code(self):
        task = self.tasks[0]
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            snapshot = run.prepare(work, task)
            (work / 'solution.py').write_text("open('generated.txt', 'w').close()\n" + SOLUTIONS[task['id']])
            self.assertEqual(run.grade(work, task, snapshot, run.clean_env(work)), 'scope_violation')

    def test_maintenance_starters_fail_before_repairs_and_fixtures_cannot_escape(self):
        self.assertEqual({t['split'] for t in self.maintenance}, {'dev', 'holdout'})
        for task in self.maintenance:
            with self.subTest(task=task['id']), tempfile.TemporaryDirectory() as folder:
                work = Path(folder)
                snapshot, env = run.prepare(work, task), run.clean_env(work)
                before = workspace.snapshot_workspace(work)
                self.assertEqual(run.grade_v3(work, task, snapshot, before, env)['status'], 'grade_failed')
                if task['id'] in MAINTENANCE_FIXES:
                    for path, text in MAINTENANCE_FIXES[task['id']].items():
                        (work / path).write_text(text)
                    self.assertEqual(run.grade_v3(work, task, snapshot, before, env)['status'], 'pass')
        for path in ('/abs.py', '../out.py', 'nested/../out.py', './relative.py'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                run.fixture({'files': {path: 'pass'}, 'editable': [path], 'visible': 'pass'})

    def test_order_alternates_between_tasks_and_repetitions(self):
        plan = [(t['id'], arm, r) for t, arm, r in run.plan(self.tasks[:2], 2)]
        self.assertEqual([arm for _, arm, _ in plan],
                         ['stock', 'template', 'template', 'stock', 'template', 'stock', 'stock', 'template'])
        stock = list(run.plan(self.tasks[:2], 3, stock_only=True))
        self.assertEqual(len(stock), 6)
        self.assertEqual({a for _, a, _ in stock}, {'stock'})

    def test_subprocess_timeout_and_output_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            env = run.clean_env(folder)
            outcome = run.command([sys.executable, '-c', 'import time; time.sleep(20)'], folder, env, 0.1)
            self.assertEqual(outcome[:2], ('timeout', None))
            with patch.object(run, 'MAX_STREAM', 4096):
                outcome = run.command([sys.executable, '-c', 'print("x" * 65536)'], folder, env, 5)
            self.assertEqual(outcome[:2], ('output_limit', None))

    def test_upstream_archives_are_checked_without_extracting(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / 'click.tar'
            with tarfile.open(archive, 'w') as bundle:
                content = b'hello\n'
                info = tarfile.TarInfo('src/data.py')
                info.size = len(content)
                bundle.addfile(info, io.BytesIO(content))
            task = {'archive': 'click.tar', 'archive_sha256': hashlib.sha256(archive.read_bytes()).hexdigest()}
            self.assertEqual(run.upstream_files(task, root), {'src/data.py': 'hello\n'})
            with self.assertRaises(ValueError):
                run.upstream_files(dict(task, archive_sha256='0' * 64), root)
            with self.assertRaises(ValueError):
                run.upstream_files(dict(task, archive='../click.tar'), root)

    def test_recovery_fixture_separates_phase_one_scope(self):
        tasks = json.loads(run.PROJECT_TASKS.read_text())
        trial = run.recovery_fixture(tasks)
        self.assertEqual(trial['phase_one_editable'], tasks[0]['editable'])
        self.assertEqual(trial['editable'], ['eval/report.py', 'eval/run.py'])
        self.assertIn(tasks[1]['prompt'], trial['prompt'])

    def test_only_pi_oauth_device_id_is_allowed_in_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            self.assertTrue(run.default_settings(path))
            for settings, allowed in [({}, True), ({'deviceId': 'test-id'}, True),
                                      ({'deviceId': 'test-id', 'packages': []}, False),
                                      ({'deviceId': {'unexpected': True}}, False)]:
                path.write_text(json.dumps(settings))
                self.assertEqual(run.default_settings(path), allowed)

    def test_cli_requires_explicit_authorization(self):
        proc = run.command([sys.executable, str(run.ROOT / 'eval/run.py'), '--agent-dir', '/tmp/reins-no-auth',
                            '--model', 'openai/example', '--thinking', 'low', '--output', '/tmp/reins-no-report'],
                           run.ROOT, run.clean_env(Path.home()), 5)
        self.assertEqual(proc[:2], ('exited', 2))


if __name__ == '__main__':
    unittest.main()
