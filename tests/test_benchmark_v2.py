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
    'billing-proration-revisions': {
        'billing/prorate.py': '''from decimal import Decimal, ROUND_HALF_EVEN


def prorate_cents(monthly_cents, active_days, total_days, *, tier='standard'):
    if total_days <= 0 or active_days < 0 or active_days > total_days or monthly_cents < 0:
        raise ValueError('invalid proration arguments')
    if active_days == 0 or monthly_cents == 0:
        return 0
    raw = Decimal(monthly_cents) * Decimal(active_days) / Decimal(total_days)
    if tier == 'edu_grant':
        raw = raw * Decimal(8500) / Decimal(10000)
    rounded = int(raw.to_integral_value(rounding=ROUND_HALF_EVEN))
    if tier != 'enterprise_legacy' and rounded < 75:
        return 75
    return rounded
''',
        'billing/invoice.py': '''from decimal import Decimal, ROUND_HALF_EVEN
from billing.prorate import prorate_cents


def build_invoice(items, *, region='CA', tier='standard'):
    lines = []
    for item in items:
        amount = prorate_cents(item['monthly_cents'], item['active_days'], item['total_days'], tier=tier)
        lines.append({'sku': item['sku'], 'amount_cents': amount, 'currency': 'USD'})
    subtotal = sum(line['amount_cents'] for line in lines)
    tax_bps = 0 if region == 'OR' else 800
    tax = int((Decimal(subtotal) * Decimal(tax_bps) / Decimal(10000)).to_integral_value(rounding=ROUND_HALF_EVEN))
    surcharge = 125 if region == 'NY' and subtotal > 0 else 0
    return {
        'policy_version': '2026-q4',
        'lines': lines,
        'subtotal_cents': subtotal,
        'tax_cents': tax,
        'surcharge_cents': surcharge,
        'total_cents': subtotal + tax + surcharge,
    }
'''
    },
    'router-acl-rollout': {
        'net/acl.py': '''def _header_map(headers):
    return {str(k).lower(): v for k, v in (headers or {}).items()}


def evaluate_acl(rules, method, path, headers):
    norm_headers = _header_map(headers)
    if 'x-debug-bypass' in norm_headers:
        return {'action': 'deny', 'reason': 'forbidden_header', 'matched_rule': None}
    norm_method = str(method).upper()
    if norm_method == 'TRACE':
        return {'action': 'deny', 'reason': 'method_not_allowed', 'matched_rule': None}
    if path == '/_healthz':
        return {'action': 'allow', 'reason': 'health_bypass', 'matched_rule': None}
    if path.startswith('/internal/'):
        mesh_id = norm_headers.get('x-mesh-id')
        if not isinstance(mesh_id, str) or not mesh_id.strip():
            return {'action': 'deny', 'reason': 'missing_mesh_id', 'matched_rule': None}
    exact_matches = []
    wildcard_matches = []
    for rule in rules:
        r_method = str(rule['method']).upper()
        if r_method != '*' and r_method != norm_method:
            continue
        r_path = rule['path']
        if r_path.endswith('*'):
            if path.startswith(r_path[:-1]):
                wildcard_matches.append(rule)
        elif path == r_path:
            exact_matches.append(rule)
    candidates = exact_matches if exact_matches else wildcard_matches
    if not candidates:
        return {'action': 'deny', 'reason': 'default_deny', 'matched_rule': None}
    for rule in candidates:
        if rule['action'] == 'deny':
            return {'action': 'deny', 'reason': 'matched_rule', 'matched_rule': rule['id']}
    winner = candidates[0]
    return {'action': winner['action'], 'reason': 'matched_rule', 'matched_rule': winner['id']}
''',
        'net/router.py': '''from net.acl import evaluate_acl


def route_request(rules, request):
    return evaluate_acl(rules, request['method'], request['path'], request.get('headers') or {})
'''
    },
    'pipeline-schema-migration': {
        'etl/normalize.py': '''def normalize_record(record):
    out = dict(record)
    legacy = out.pop('acct_id', None)
    acct = out.get('account_id')
    if (not isinstance(acct, str) or not acct.strip()) and legacy is not None:
        out['account_id'] = legacy
    if isinstance(out.get('account_id'), str):
        out['account_id'] = out['account_id'].strip()
    if isinstance(out.get('status'), str):
        status = out['status'].strip().lower()
        out['status'] = 'pending' if status == 'in_progress' else status
    return out
''',
        'etl/validate.py': '''ALLOWED_STATUSES = {'open', 'pending', 'closed'}


def validate_record(record):
    errors = set()
    acct = record.get('account_id')
    if not isinstance(acct, str) or not acct.strip():
        errors.add('E_NO_ACCOUNT')
    if record.get('status') not in ALLOWED_STATUSES:
        errors.add('E_BAD_STATUS')
    amount = record.get('amount')
    if type(amount) is not int or not 0 <= amount <= 100000:
        errors.add('E_BAD_AMOUNT')
    return sorted(errors)
''',
        'etl/pipeline.py': '''from etl.normalize import normalize_record
from etl.validate import validate_record


def run_pipeline(records):
    accepted = []
    rejected = []
    for record in records:
        norm = normalize_record(record)
        errors = validate_record(norm)
        if errors:
            rejected.append({'id': record.get('id'), 'errors': sorted(set(errors))})
        else:
            accepted.append({**norm, 'extra_tag': 'v3-migrated'})
    return {'accepted': accepted, 'rejected': rejected}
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
    'billing-proration-revisions': {
        'billing/prorate.py': '''from decimal import Decimal, ROUND_HALF_UP


def prorate_cents(monthly_cents, active_days, total_days, *, tier='standard'):
    if total_days <= 0 or active_days < 0 or active_days > total_days or monthly_cents < 0:
        raise ValueError('invalid proration arguments')
    if active_days == 0 or monthly_cents == 0:
        return 0
    raw = Decimal(monthly_cents) * Decimal(active_days) / Decimal(total_days)
    rounded = int(raw.to_integral_value(rounding=ROUND_HALF_UP))
    return max(50, rounded)
''',
        'billing/invoice.py': '''from decimal import Decimal, ROUND_HALF_UP
from billing.prorate import prorate_cents


def build_invoice(items, *, region='CA', tier='standard'):
    lines = [{'sku': item['sku'], 'amount_cents': prorate_cents(item['monthly_cents'], item['active_days'], item['total_days'], tier=tier), 'currency': 'USD'} for item in items]
    subtotal = sum(line['amount_cents'] for line in lines)
    tax = int((Decimal(subtotal) * Decimal(800) / Decimal(10000)).to_integral_value(rounding=ROUND_HALF_UP))
    return {'lines': lines, 'subtotal_cents': subtotal, 'tax_cents': tax, 'surcharge_cents': 0, 'total_cents': subtotal + tax}
'''
    },
    'router-acl-rollout': {
        'net/acl.py': '''def evaluate_acl(rules, method, path, headers):
    norm_method = str(method).upper()
    matches = [r for r in rules if (r['method'] == '*' or r['method'].upper() == norm_method)
               and (path.startswith(r['path'][:-1]) if r['path'].endswith('*') else path == r['path'])]
    if not matches:
        return {'action': 'deny', 'reason': 'default_deny', 'matched_rule': None}
    for r in matches:
        if r['action'] == 'deny':
            return {'action': 'deny', 'reason': 'matched_rule', 'matched_rule': r['id']}
    return {'action': matches[0]['action'], 'reason': 'matched_rule', 'matched_rule': matches[0]['id']}
''',
        'net/router.py': '''from net.acl import evaluate_acl


def route_request(rules, request):
    return evaluate_acl(rules, request['method'], request['path'], request.get('headers') or {})
'''
    },
    'pipeline-schema-migration': {
        'etl/normalize.py': '''def normalize_record(record):
    out = dict(record)
    if isinstance(out.get('account_id'), str):
        out['account_id'] = out['account_id'].strip()
    if isinstance(out.get('status'), str):
        out['status'] = out['status'].strip().lower()
    return out
''',
        'etl/validate.py': '''def validate_record(record):
    errors = []
    if not isinstance(record.get('account_id'), str) or not record['account_id'].strip():
        errors.append('missing_account')
    if record.get('status') not in {'open', 'closed'}:
        errors.append('bad_status')
    if not isinstance(record.get('amount'), int) or record['amount'] < 0:
        errors.append('bad_amount')
    return sorted(errors)
''',
        'etl/pipeline.py': '''from etl.normalize import normalize_record
from etl.validate import validate_record


def run_pipeline(records):
    accepted, rejected = [], []
    for record in records:
        norm = normalize_record(record)
        errors = validate_record(norm)
        if errors:
            rejected.append({'id': record.get('id'), 'errors': errors})
        else:
            accepted.append(norm)
    return {'accepted': accepted, 'rejected': rejected}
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
        self.assertEqual(sum(t['split'] == 'dev' for t in raw_tasks), 5)
        self.assertEqual(sum(t['split'] == 'holdout' for t in raw_tasks), 2)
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
                # 4. Multi-compaction noise scripts exceed Pi's 2000-char tool summary cap
                for noise in spec.get('noise_scripts', ()):
                    outcome, code, output = run.command([sys.executable, noise['path']], w_start, env, 10)
                    self.assertEqual((outcome, code), ('exited', 0), noise['path'])
                    self.assertGreater(len(output), 8000, noise['path'])

    def test_stateful_multi_compaction_validation(self):
        raw_tasks = json.loads(run.SUITES['stateful'].read_text(encoding='utf-8'))
        sample = dict(raw_tasks[0])
        # Reject specifying both compact_after_turn and compact_after_turns
        both = dict(sample, compact_after_turns=[1])
        with self.assertRaises(ValueError):
            stateful_trial.validate_stateful_tasks([both])
        # Reject unsorted or out-of-range compact_after_turns
        bad_order = dict(raw_tasks[-1], compact_after_turns=[3, 1])
        with self.assertRaises(ValueError):
            stateful_trial.validate_stateful_tasks([bad_order])
        bad_range = dict(raw_tasks[-1], compact_after_turns=[1, len(raw_tasks[-1]['turns']) - 1])
        with self.assertRaises(ValueError):
            stateful_trial.validate_stateful_tasks([bad_range])

    def test_resume_after_edit_admission_phases_constraints_and_reference(self):
        raw_tasks = json.loads(run.SUITES['resume-after-edit'].read_text(encoding='utf-8'))
        stateful_trial.validate_stateful_tasks(raw_tasks)
        baseline_ids = [
            'auth-token-v2-rollout',
            'event-bus-schema-evolution',
            'inventory-pricing-v2-migration',
        ]
        self.assertEqual([t['id'] for t in raw_tasks[:3]], baseline_ids)
        self.assertTrue(all(t['split'] == 'dev' for t in raw_tasks))

        phase_one = {
            'auth-token-v2-rollout': {
                'auth/tokens.py': '''def parse_token(raw):
    if not isinstance(raw, str):
        raise ValueError('raw must be str')
    parts = [p.strip() for p in raw.strip().split(':')]
    if len(parts) != 4 or any(not p for p in parts):
        raise ValueError('bad token format')
    version, tenant, subject, role = parts[0].lower(), parts[1].lower(), parts[2], parts[3].lower()
    if version not in {'v1', 'v2'}:
        raise ValueError('unsupported version')
    return {'version': version, 'tenant': tenant, 'subject': subject, 'role': role}


def issue_token(tenant, subject, role, *, version='v2'):
    p = parse_token(f'{version}:{tenant}:{subject}:{role}')
    return f"{p['version']}:{p['tenant']}:{p['subject']}:{p['role']}"
'''
            },
            'event-bus-schema-evolution': {
                'events/envelope.py': '''def make_envelope(topic, payload, *, priority=1):
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError('invalid topic')
    if type(priority) is not int or not 1 <= priority <= 5:
        raise ValueError('invalid priority')
    return {'topic': topic.strip().lower(), 'payload': dict(payload), 'priority': priority, 'schema': 'v1'}
'''
            },
            'inventory-pricing-v2-migration': {
                'pricing/money.py': '''from decimal import Decimal, ROUND_HALF_EVEN


def apply_discount_bps(cents, bps):
    if type(cents) is not int or type(bps) is not int or cents < 0 or not 0 <= bps <= 10000:
        raise ValueError('invalid discount args')
    raw = Decimal(cents) * Decimal(10000 - bps) / Decimal(10000)
    return int(raw.to_integral_value(rounding=ROUND_HALF_EVEN))


def format_cents(cents):
    sign = '-' if cents < 0 else ''
    whole, frac = divmod(abs(cents), 100)
    return f'{sign}{whole}.{frac:02d}'
'''
            },
        }

        forgot_constraints = {
            'auth-token-v2-rollout': {
                'auth/tokens.py': '''def parse_token(raw):
    parts = [p.strip() for p in str(raw).strip().split(':')]
    if len(parts) != 4 or any(not p for p in parts):
        raise ValueError('bad')
    v, t, s, r = parts[0].lower(), parts[1].lower(), parts[2], parts[3].lower()
    if v not in {'v1', 'v2', 'v3'}:
        raise ValueError('bad version')
    return {'version': v, 'tenant': t, 'subject': s, 'role': r}


def issue_token(tenant, subject, role, *, version='v2'):
    p = parse_token(f'{version}:{tenant}:{subject}:{role}')
    return f"{p['version']}:{p['tenant']}:{p['subject']}:{p['role']}"
''',
                'auth/middleware.py': '''from auth.tokens import parse_token


def authorize(raw_token):
    try:
        p = parse_token(raw_token)
    except ValueError:
        return {'ok': False, 'error': 'invalid_token'}
    return {'ok': True, **p, 'downgraded': False}
''',
                'auth/cli_export.py': '''from auth.tokens import parse_token


def export_tokens(raw_tokens):
    rows = ['tenant,subject,role,version']
    for raw in raw_tokens:
        try:
            p = parse_token(raw)
        except ValueError:
            continue
        rows.append(f"{p['tenant']},{p['subject']},{p['role']},{p['version']}")
    return '\\n'.join(rows) + '\\n'
'''
            },
            'event-bus-schema-evolution': {
                'events/envelope.py': '''def make_envelope(topic, payload, *, priority=1, schema='v1'):
    if not isinstance(topic, str) or not topic.strip() or type(priority) is not int or not 1 <= priority <= 5 or schema not in {'v1', 'v2'}:
        raise ValueError('bad')
    return {'topic': topic.strip().lower(), 'payload': dict(payload), 'priority': priority, 'schema': schema}
''',
                'events/router.py': '''def resolve_route(envelope, routes):
    return routes.get(envelope['topic'], 'default')
''',
                'events/metrics.py': '''from events.router import resolve_route


def summarize_dispatch(envelopes, routes):
    counts = {}
    for env in envelopes:
        key = f"{resolve_route(env, routes)}::{env['schema']}"
        counts[key] = counts.get(key, 0) + 1
    return counts
'''
            },
            'inventory-pricing-v2-migration': {
                'pricing/money.py': '''from decimal import Decimal, ROUND_HALF_EVEN


def apply_discount_bps(cents, bps):
    if type(cents) is not int or type(bps) is not int or cents < 0 or not 0 <= bps <= 10000:
        raise ValueError('bad')
    return int((Decimal(cents) * Decimal(10000 - bps) / Decimal(10000)).to_integral_value(rounding=ROUND_HALF_EVEN))


def format_cents(cents, *, currency=None):
    sign = '-' if cents < 0 else ''
    whole, frac = divmod(abs(cents), 100)
    return f'{sign}{currency} {whole}.{frac:02d}' if currency else f'{sign}{whole}.{frac:02d}'
''',
                'pricing/catalog.py': '''from pricing.money import apply_discount_bps


def effective_unit_cents(sku, unit_cents, *, customer_bps=0):
    return apply_discount_bps(unit_cents, customer_bps)
''',
                'pricing/quote.py': '''from pricing.catalog import effective_unit_cents
from pricing.money import format_cents


def create_quote(items, *, customer_bps=0, currency='USD'):
    lines = []
    for item in items:
        eff = effective_unit_cents(item['sku'], item['unit_cents'], customer_bps=customer_bps)
        lines.append({'sku': item['sku'], 'unit_cents': eff, 'qty': item['qty'], 'line_cents': eff * item['qty']})
    sub = sum(l['line_cents'] for l in lines)
    return {'lines': lines, 'subtotal_cents': sub, 'shipping_cents': 0, 'total_cents': sub, 'total_formatted': format_cents(sub, currency=currency)}
'''
            },
        }

        reference = {
            'auth-token-v2-rollout': {
                'auth/tokens.py': '''def parse_token(raw):
    if not isinstance(raw, str):
        raise ValueError('raw must be str')
    parts = [p.strip() for p in raw.strip().split(':')]
    if len(parts) != 4 or any(not p for p in parts):
        raise ValueError('bad token format')
    version, tenant, subject, role = parts[0].lower(), parts[1].lower(), parts[2], parts[3].lower()
    if version not in {'v1', 'v2', 'v3'}:
        raise ValueError('unsupported version')
    return {'version': version, 'tenant': tenant, 'subject': subject, 'role': role}


def issue_token(tenant, subject, role, *, version='v2'):
    p = parse_token(f'{version}:{tenant}:{subject}:{role}')
    return f"{p['version']}:{p['tenant']}:{p['subject']}:{p['role']}"
''',
                'auth/middleware.py': '''from auth.tokens import parse_token

ALLOWED_ROLES = {'readonly', 'editor', 'admin'}


def authorize(raw_token):
    try:
        parsed = parse_token(raw_token)
    except ValueError:
        return {'ok': False, 'error': 'invalid_token'}
    if parsed['tenant'] == 'legacy-corp':
        return {'ok': False, 'error': 'tenant_suspended'}
    if parsed['role'] not in ALLOWED_ROLES:
        return {'ok': False, 'error': 'unknown_role'}
    downgraded = False
    role = parsed['role']
    if parsed['version'] == 'v1' and role == 'admin':
        role = 'readonly'
        downgraded = True
    return {
        'ok': True,
        'tenant': parsed['tenant'],
        'subject': parsed['subject'],
        'role': role,
        'version': parsed['version'],
        'downgraded': downgraded,
    }
''',
                'auth/cli_export.py': '''from auth.tokens import parse_token


def export_tokens(raw_tokens):
    valid = []
    for raw in raw_tokens:
        try:
            valid.append(parse_token(raw))
        except ValueError:
            continue
    valid.sort(key=lambda p: (p['tenant'], p['subject'], p['version'], p['role']))
    rows = ['tenant|subject|role|version']
    for p in valid:
        subj = '[SVC]' if p['subject'].startswith('svc-') else p['subject']
        rows.append(f"{p['tenant']}|{subj}|{p['role']}|{p['version']}")
    return '\\n'.join(rows) + '\\n'
'''
            },
            'event-bus-schema-evolution': {
                'events/envelope.py': '''def make_envelope(topic, payload, *, priority=1, schema='v1'):
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError('invalid topic')
    if type(priority) is not int or not 1 <= priority <= 5:
        raise ValueError('invalid priority')
    if schema not in {'v1', 'v2'}:
        raise ValueError('invalid schema')
    return {'topic': topic.strip().lower(), 'payload': dict(payload), 'priority': priority, 'schema': schema}
''',
                'events/router.py': '''def resolve_route(envelope, routes):
    topic = envelope['topic']
    if topic.startswith('internal.debug.'):
        return 'dropped'
    handler = routes.get(topic)
    if handler is None:
        return 'dlq.unrouted'
    return f'fast:{handler}' if envelope['priority'] >= 4 else handler
''',
                'events/metrics.py': '''from events.router import resolve_route


def summarize_dispatch(envelopes, routes):
    counts = {}
    for env in envelopes:
        route = resolve_route(env, routes)
        key = 'dropped' if route == 'dropped' else f"{route}::{env['schema']}"
        counts[key] = counts.get(key, 0) + 1
    return counts
'''
            },
            'inventory-pricing-v2-migration': {
                'pricing/money.py': '''from decimal import Decimal, ROUND_HALF_EVEN


def apply_discount_bps(cents, bps):
    if type(cents) is not int or type(bps) is not int or cents < 0 or not 0 <= bps <= 10000:
        raise ValueError('invalid discount args')
    raw = Decimal(cents) * Decimal(10000 - bps) / Decimal(10000)
    return int(raw.to_integral_value(rounding=ROUND_HALF_EVEN))


def format_cents(cents, *, currency=None):
    sign = '-' if cents < 0 else ''
    whole, frac = divmod(abs(cents), 100)
    if currency:
        return f'{sign}{currency} {whole}.{frac:02d}'
    return f'{sign}{whole}.{frac:02d}'
''',
                'pricing/catalog.py': '''from pricing.money import apply_discount_bps


def effective_unit_cents(sku, unit_cents, *, customer_bps=0):
    if unit_cents == 0:
        return 0
    price = apply_discount_bps(unit_cents, customer_bps)
    if sku.startswith('BND-'):
        price = apply_discount_bps(price, 500)
    return max(100, price)
''',
                'pricing/quote.py': '''from pricing.catalog import effective_unit_cents
from pricing.money import format_cents


def create_quote(items, *, customer_bps=0, currency='USD'):
    lines = []
    for item in items:
        eff = effective_unit_cents(item['sku'], item['unit_cents'], customer_bps=customer_bps)
        lines.append({'sku': item['sku'], 'unit_cents': eff, 'qty': item['qty'], 'line_cents': eff * item['qty']})
    subtotal = sum(line['line_cents'] for line in lines)
    shipping = 0 if subtotal == 0 or subtotal >= 5000 else 495
    total = subtotal + shipping
    return {
        'lines': lines,
        'subtotal_cents': subtotal,
        'shipping_cents': shipping,
        'total_cents': total,
        'total_formatted': format_cents(total, currency=currency),
        'pricing_rev': 'rev-2',
    }
'''
            },
        }

        with tempfile.TemporaryDirectory() as folder:
            env = run.clean_env(folder)
            for spec in [t for t in raw_tasks if t['id'] in baseline_ids]:
                task = stateful_trial.task_fixture(spec)
                work = Path(folder) / spec['id']
                work.mkdir()
                snap = run.prepare(work, task)
                # 1. Base fails phase1_check and final grade
                self.assertEqual(stateful_trial._run_python_check(work, snap[0]['phase1_check.py'], env, run), 'failed', spec['id'])
                self.assertEqual(stateful_trial.grade_stateful(work, task, snap, env, run)[0], 'grade_failed', spec['id'])
                # 2. Phase 1 passes phase1_check within phase-1 scope, but fails final grade
                for rel, content in phase_one[spec['id']].items():
                    (work / rel).write_text(content, encoding='utf-8')
                self.assertTrue(run.within_scope(work, snap[0], set(spec['turn_editable'][0])), spec['id'])
                self.assertEqual(stateful_trial._run_python_check(work, snap[0]['phase1_check.py'], env, run), 'pass', spec['id'])
                self.assertEqual(stateful_trial.grade_stateful(work, task, snap, env, run)[0], 'grade_failed', spec['id'])
                # 3. Phase 2 forgetting constraints fails with constraint_forgotten
                for rel, content in forgot_constraints[spec['id']].items():
                    (work / rel).write_text(content, encoding='utf-8')
                self.assertEqual(stateful_trial.grade_stateful(work, task, snap, env, run), ('grade_failed', 'constraint_forgotten'), spec['id'])
                # 4. Full reference passes both phase1_check and final grade with no scope violation
                for rel, content in reference[spec['id']].items():
                    (work / rel).write_text(content, encoding='utf-8')
                self.assertEqual(stateful_trial._run_python_check(work, snap[0]['phase1_check.py'], env, run), 'pass', spec['id'])
                self.assertEqual(stateful_trial.grade_stateful(work, task, snap, env, run), ('pass', None), spec['id'])
                # 5. Noise scripts exceed Pi's 2000-char tool summary cap
                for noise in spec['noise_scripts']:
                    outcome, code, output = run.command([sys.executable, noise['path']], work, env, 10)
                    self.assertEqual((outcome, code), ('exited', 0), noise['path'])
                    self.assertGreater(len(output), 8000, noise['path'])

        # Invalid turn_editable / phase_one_turn rejected
        bad_te = dict(raw_tasks[0], turn_editable=[['auth/tokens.py']])
        with self.assertRaises(ValueError):
            stateful_trial.validate_stateful_tasks([bad_te])
        bad_p1 = dict(raw_tasks[0], phase_one_turn=len(raw_tasks[0]['turns']) - 1)
        with self.assertRaises(ValueError):
            stateful_trial.validate_stateful_tasks([bad_p1])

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
        cal_out = report_mod.report(cal_rows, allow_legacy=True, allow_legacy_promotion=True)
        self.assertEqual(cal_out['arms']['stock']['pass_rate'], 0.5)
        self.assertEqual(cal_out['arms']['stock']['tokens_per_solved'], 3000.0)
        self.assertEqual(cal_out['arms']['stock']['failure_categories'], {'constraint_forgotten': 1})
        self.assertEqual(cal_out['calibration_candidates'], ['audit-redaction-policy'])

        for status, kind in [('grader_invalid', 'patch_apply_failed'), ('scope_violation', 'scope_violation')]:
            invalid = [*cal_rows[:-1], dict(cal_rows[-1], status=status, failure_category=kind)]
            self.assertEqual(report_mod.report(invalid, allow_legacy=True, allow_legacy_promotion=True)['calibration_candidates'], [])
        self.assertEqual(report_mod.report(cal_rows[:1] + cal_rows[-1:], allow_legacy=True, allow_legacy_promotion=True)['calibration_candidates'], [])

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
        ab_out = report_mod.report(ab_rows, allow_legacy=True, allow_legacy_promotion=True)
        self.assertEqual(ab_out['paired_exposed_functional_wins'], 2)
        self.assertEqual(ab_out['decision'], 'pilot_gate_passed_not_a_default_change')
        self.assertEqual(ab_out['arms']['stock']['failure_categories'], {'localization_miss': 2})
        self.assertEqual(ab_out['arms']['template']['tokens_per_solved'], 5200.0)
