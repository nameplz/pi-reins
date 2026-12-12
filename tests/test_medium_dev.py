import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'eval'))
import run


MEDIUM_REFERENCES = {
    'cron-scheduler-semantics': {
        'sched/parser.py': '''def parse_field(token, minimum, maximum, *, is_dow=False):
    if not token:
        raise ValueError('empty cron field')
    out = set()
    for part in token.split(','):
        if not part:
            raise ValueError('empty list element')
        step = 1
        if '/' in part:
            base, step_str = part.split('/', 1)
            if not step_str.isdigit() or int(step_str) <= 0:
                raise ValueError('invalid step')
            step = int(step_str)
        else:
            base = part
        if base == '*':
            lo, hi = minimum, (7 if is_dow else maximum)
            vals = range(minimum, maximum + 1, step)
        elif '-' in base:
            a_s, b_s = base.split('-', 1)
            if not (a_s.isdigit() and b_s.isdigit()):
                raise ValueError('invalid range')
            lo, hi = int(a_s), int(b_s)
            max_allowed = 7 if is_dow else maximum
            if lo < minimum or hi > max_allowed or lo > hi:
                raise ValueError('range out of bounds')
            vals = range(lo, hi + 1, step)
        else:
            if not base.isdigit():
                raise ValueError('invalid value')
            val = int(base)
            max_allowed = 7 if is_dow else maximum
            if val < minimum or val > max_allowed:
                raise ValueError('value out of bounds')
            vals = (val,)
        for v in vals:
            out.add(0 if (is_dow and v == 7) else v)
    return out


def parse_cron(expr):
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError('expected 5 fields')
    return {
        'minute': parse_field(parts[0], 0, 59),
        'hour': parse_field(parts[1], 0, 23),
        'dom': parse_field(parts[2], 1, 31),
        'month': parse_field(parts[3], 1, 12),
        'dow': parse_field(parts[4], 0, 6, is_dow=True),
        'dom_wild': parts[2] == '*',
        'dow_wild': parts[4] == '*',
    }
''',
        'sched/matcher.py': '''def matches_date(spec, dt):
    if dt.month not in spec['month']:
        return False
    dow = (dt.weekday() + 1) % 7
    dom_ok = dt.day in spec['dom']
    dow_ok = dow in spec['dow']
    if not spec['dom_wild'] and not spec['dow_wild']:
        return dom_ok or dow_ok
    return dom_ok and dow_ok


def matches(spec, dt):
    return matches_date(spec, dt) and dt.hour in spec['hour'] and dt.minute in spec['minute']
''',
        'sched/planner.py': '''from datetime import timedelta
from sched.matcher import matches, matches_date


def next_timestamps(spec, start_dt, count):
    if count < 0:
        raise ValueError('negative count')
    if count == 0:
        return []
    cur = start_dt.replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit_year = start_dt.year + 8
    out = []
    hours = sorted(spec['hour'])
    minutes = sorted(spec['minute'])
    while len(out) < count:
        if cur.year > limit_year:
            raise ValueError('no matching calendar date within 8 years')
        if not matches_date(spec, cur):
            cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if cur.hour not in spec['hour']:
            nxt = [h for h in hours if h > cur.hour]
            if nxt:
                cur = cur.replace(hour=nxt[0], minute=minutes[0])
            else:
                cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if cur.minute not in spec['minute']:
            nxt = [m for m in minutes if m > cur.minute]
            if nxt:
                cur = cur.replace(minute=nxt[0])
            else:
                cur = (cur + timedelta(hours=1)).replace(minute=0)
            continue
        if matches(spec, cur):
            out.append(cur)
        cur += timedelta(minutes=1)
    return out
''',
        'sched/api.py': '''from datetime import datetime
from sched.parser import parse_cron
from sched.planner import next_timestamps


def next_runs(expr, start_iso, count):
    spec = parse_cron(expr)
    start = datetime.fromisoformat(start_iso.replace('Z', '+00:00'))
    return [dt.strftime('%Y-%m-%dT%H:%M:%SZ') for dt in next_timestamps(spec, start, count)]
''',
    },
    'dep-graph-backtracking-resolver': {
        'pkg/spec.py': '''def parse_version(text):
    parts = text.strip().split('.')
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise ValueError(f'invalid version: {text}')
    return tuple(int(p) for p in parts)


def _match_single(ver, clause):
    clause = clause.strip()
    if clause == '*' or not clause:
        return True
    if clause.startswith('^'):
        maj, mino, pat = parse_version(clause[1:])
        if maj > 0:
            upper = (maj + 1, 0, 0)
        elif mino > 0:
            upper = (0, mino + 1, 0)
        else:
            upper = (0, 0, pat + 1)
        return (maj, mino, pat) <= ver < upper
    for op in ('==', '>=', '<=', '>', '<'):
        if clause.startswith(op):
            target = parse_version(clause[len(op):])
            if op == '==':
                return ver == target
            if op == '>=':
                return ver >= target
            if op == '<=':
                return ver <= target
            if op == '>':
                return ver > target
            return ver < target
    return ver == parse_version(clause)


def satisfies(version_str, constraint):
    ver = parse_version(version_str)
    return all(_match_single(ver, clause) for clause in constraint.split(','))
''',
        'pkg/graph.py': '''import heapq


class CycleError(ValueError):
    pass


def topo_sort(deps_by_pkg):
    indegree = {pkg: 0 for pkg in deps_by_pkg}
    dependents = {pkg: [] for pkg in deps_by_pkg}
    for pkg, deps in deps_by_pkg.items():
        for dep in deps:
            dependents[dep].append(pkg)
            indegree[pkg] += 1
    ready = [pkg for pkg, deg in indegree.items() if deg == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        cur = heapq.heappop(ready)
        order.append(cur)
        for nxt in dependents[cur]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                heapq.heappush(ready, nxt)
    if len(order) != len(deps_by_pkg):
        raise CycleError('dependency cycle detected')
    return order
''',
        'pkg/lockfile.py': '''def format_lockfile(resolved, install_order):
    if not install_order:
        return ''
    return '\\n'.join(f'{name}=={resolved[name]}' for name in install_order) + '\\n'
''',
        'pkg/resolver.py': '''from pkg.spec import parse_version, satisfies
from pkg.graph import topo_sort
from pkg.lockfile import format_lockfile


def resolve(registry, roots):
    if not roots:
        return {'resolved': {}, 'order': [], 'lockfile': ''}

    def backtrack(chosen, pending):
        unresolved = sorted(p for p in pending if p not in chosen)
        if not unresolved:
            return dict(chosen)
        name = unresolved[0]
        if name not in registry:
            return None
        constraints = pending[name]
        candidates = sorted(registry[name].keys(), key=parse_version, reverse=True)
        for ver in candidates:
            if not all(satisfies(ver, c) for c in constraints):
                continue
            deps = registry[name][ver]
            conflict = False
            next_pending = {k: list(v) for k, v in pending.items()}
            for dep, cstr in deps.items():
                if dep in chosen and not satisfies(chosen[dep], cstr):
                    conflict = True
                    break
                next_pending.setdefault(dep, []).append(cstr)
            if conflict:
                continue
            next_chosen = dict(chosen)
            next_chosen[name] = ver
            ans = backtrack(next_chosen, next_pending)
            if ans is not None:
                return ans
        return None

    init_pending = {k: [v] for k, v in roots.items()}
    resolved = backtrack({}, init_pending)
    if resolved is None:
        raise ValueError('unsatisfiable dependency constraints')
    deps_map = {pkg: list(registry[pkg][ver].keys()) for pkg, ver in resolved.items()}
    order = topo_sort(deps_map)
    return {'resolved': resolved, 'order': order, 'lockfile': format_lockfile(resolved, order)}
''',
    },
    'log-query-dsl-aggregations': {
        'query/lexer.py': '''def tokenize(expr):
    tokens = []
    i, n = 0, len(expr)
    while i < n:
        ch = expr[i]
        if ch.isspace():
            i += 1
            continue
        if ch in '()':
            tokens.append((ch, ch))
            i += 1
            continue
        if expr[i:i+2] in ('==', '!=', '<=', '>='):
            tokens.append(('OP', expr[i:i+2]))
            i += 2
            continue
        if ch in '<>':
            tokens.append(('OP', ch))
            i += 1
            continue
        if ch == '"':
            i += 1
            buf = []
            closed = False
            while i < n:
                c = expr[i]
                if c == '\\\\':
                    if i + 1 >= n:
                        raise ValueError('unterminated escape')
                    buf.append(expr[i + 1])
                    i += 2
                elif c == '"':
                    i += 1
                    closed = True
                    break
                else:
                    buf.append(c)
                    i += 1
            if not closed:
                raise ValueError('unterminated string')
            tokens.append(('STR', ''.join(buf)))
            continue
        if ch.isdigit() or (ch == '-' and i + 1 < n and expr[i + 1].isdigit()):
            j = i + 1
            has_dot = False
            while j < n and (expr[j].isdigit() or (expr[j] == '.' and not has_dot)):
                if expr[j] == '.':
                    has_dot = True
                j += 1
            raw = expr[i:j]
            tokens.append(('NUM', float(raw) if has_dot else int(raw)))
            i = j
            continue
        if ch.isalpha() or ch == '_':
            j = i + 1
            while j < n and (expr[j].isalnum() or expr[j] in '_.'):
                j += 1
            word = expr[i:j]
            upper = word.upper()
            if upper in ('AND', 'OR', 'NOT'):
                tokens.append((upper, upper))
            elif upper == 'TRUE':
                tokens.append(('BOOL', True))
            elif upper == 'FALSE':
                tokens.append(('BOOL', False))
            elif upper == 'NULL':
                tokens.append(('NULL', None))
            else:
                tokens.append(('IDENT', word))
            i = j
            continue
        raise ValueError(f'unexpected character: {ch!r}')
    return tokens
''',
        'query/ast_nodes.py': '''class Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def consume(self, expected=None):
        tok = self.peek()
        if tok is None or (expected and tok[0] != expected):
            raise ValueError(f'unexpected token: {tok}')
        self.pos += 1
        return tok

    def parse(self):
        if not self.tokens:
            raise ValueError('empty expression')
        node = self.parse_or()
        if self.peek() is not None:
            raise ValueError('trailing tokens')
        return node

    def parse_or(self):
        node = self.parse_and()
        while self.peek() and self.peek()[0] == 'OR':
            self.consume('OR')
            node = ('OR', node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_not()
        while self.peek() and self.peek()[0] == 'AND':
            self.consume('AND')
            node = ('AND', node, self.parse_not())
        return node

    def parse_not(self):
        if self.peek() and self.peek()[0] == 'NOT':
            self.consume('NOT')
            return ('NOT', self.parse_not())
        return self.parse_primary()

    def parse_primary(self):
        tok = self.peek()
        if tok is None:
            raise ValueError('unexpected end of expression')
        if tok[0] == '(':
            self.consume('(')
            node = self.parse_or()
            self.consume(')')
            return node
        left = self.consume('IDENT')
        op = self.consume('OP')
        rhs = self.peek()
        if rhs is None or rhs[0] not in ('STR', 'NUM', 'BOOL', 'NULL', 'IDENT'):
            raise ValueError(f'expected value, got {rhs}')
        self.consume()
        return ('CMP', op[1], left, rhs)
''',
        'query/evaluator.py': '''def lookup(record, path):
    cur = record
    for part in path.split('.'):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def evaluate(node, record):
    kind = node[0]
    if kind == 'OR':
        return evaluate(node[1], record) or evaluate(node[2], record)
    if kind == 'AND':
        return evaluate(node[1], record) and evaluate(node[2], record)
    if kind == 'NOT':
        return not evaluate(node[1], record)
    _, op, left_tok, right_tok = node
    lv = lookup(record, left_tok[1])
    rv = lookup(record, right_tok[1]) if right_tok[0] == 'IDENT' else right_tok[1]
    if op == '==':
        if isinstance(lv, bool) != isinstance(rv, bool):
            return False
        return lv == rv
    if op == '!=':
        if isinstance(lv, bool) != isinstance(rv, bool):
            return True
        return lv != rv
    if lv is None or rv is None:
        return False
    if _is_num(lv) and _is_num(rv):
        pass
    elif isinstance(lv, str) and isinstance(rv, str):
        pass
    else:
        return False
    if op == '<':
        return lv < rv
    if op == '<=':
        return lv <= rv
    if op == '>':
        return lv > rv
    return lv >= rv
''',
        'query/engine.py': '''import math
from query.lexer import tokenize
from query.ast_nodes import Parser
from query.evaluator import evaluate, lookup


def run_query(records, *, where=None, group_by=None, metrics=None):
    ast = Parser(tokenize(where)).parse() if where is not None else None
    rows = [r for r in records if ast is None or evaluate(ast, r)]
    groups = {}
    if group_by is not None:
        buckets = {}
        for r in rows:
            key = lookup(r, group_by)
            if key is None:
                continue
            buckets.setdefault(key, []).append(r)
        for key in sorted(buckets.keys(), key=str):
            items = buckets[key]
            agg = {}
            for alias, (fn, field) in (metrics or {}).items():
                if fn == 'count':
                    agg[alias] = len(items)
                else:
                    nums = [v for v in (lookup(item, field) for item in items)
                            if isinstance(v, (int, float)) and not isinstance(v, bool)]
                    if not nums:
                        agg[alias] = None
                    elif fn == 'sum':
                        agg[alias] = sum(nums)
                    elif fn == 'avg':
                        agg[alias] = sum(nums) / len(nums)
                    elif fn == 'p95':
                        s = sorted(nums)
                        agg[alias] = s[math.ceil(0.95 * len(s)) - 1]
                    else:
                        raise ValueError(f'unknown metric: {fn}')
            groups[key] = agg
    return {'rows': rows, 'groups': groups}
''',
    },
    'mini-kv-wal-compaction': {
        'kv/codec.py': '''import struct
import zlib

HEADER = struct.Struct('>II')  # payload_len, crc32


class CorruptionError(ValueError):
    pass


def encode_frame(op, key, value=None):
    if op not in ('SET', 'DEL'):
        raise ValueError(f'invalid op: {op}')
    k_bytes = key.encode('utf-8')
    v_bytes = b'' if value is None else value.encode('utf-8')
    op_byte = b'S' if op == 'SET' else b'D'
    payload = op_byte + struct.pack('>I', len(k_bytes)) + k_bytes + v_bytes
    crc = zlib.crc32(payload) & 0xFFFFFFFF
    return HEADER.pack(len(payload), crc) + payload


def decode_frame(payload):
    if len(payload) < 5:
        raise CorruptionError('truncated payload')
    op_byte = payload[:1]
    k_len = struct.unpack('>I', payload[1:5])[0]
    if 5 + k_len > len(payload):
        raise CorruptionError('bad key length')
    key = payload[5:5 + k_len].decode('utf-8')
    val_bytes = payload[5 + k_len:]
    if op_byte == b'S':
        return 'SET', key, val_bytes.decode('utf-8')
    if op_byte == b'D':
        return 'DEL', key, None
    raise CorruptionError('unknown op byte')
''',
        'kv/wal.py': '''from pathlib import Path
import zlib
from kv.codec import CorruptionError, HEADER, decode_frame


def append_record(path, frame_bytes):
    with open(path, 'ab') as f:
        f.write(frame_bytes)
        f.flush()


def replay(path):
    p = Path(path)
    if not p.exists():
        return {}
    raw = p.read_bytes()
    data = {}
    pos = 0
    n = len(raw)
    while pos < n:
        if pos + HEADER.size > n:
            with p.open('r+b') as f:
                f.truncate(pos)
            break
        length, expected_crc = HEADER.unpack_from(raw, pos)
        end = pos + HEADER.size + length
        if end > n:
            with p.open('r+b') as f:
                f.truncate(pos)
            break
        payload = raw[pos + HEADER.size:end]
        if (zlib.crc32(payload) & 0xFFFFFFFF) != expected_crc:
            if end == n:
                with p.open('r+b') as f:
                    f.truncate(pos)
                break
            raise CorruptionError(f'mid-log CRC mismatch at offset {pos}')
        try:
            op, key, val = decode_frame(payload)
        except (CorruptionError, UnicodeDecodeError) as exc:
            if end == n:
                with p.open('r+b') as f:
                    f.truncate(pos)
                break
            raise CorruptionError(f'mid-log decode error at offset {pos}') from exc
        if op == 'SET':
            data[key] = val
        else:
            data.pop(key, None)
        pos = end
    return data
''',
        'kv/compactor.py': '''import os
from pathlib import Path
from kv.codec import encode_frame
from kv.wal import replay


def compact(path):
    p = Path(path)
    live = replay(p)
    tmp = p.with_name(p.name + '.compact.tmp')
    with tmp.open('wb') as f:
        for key in sorted(live.keys()):
            f.write(encode_frame('SET', key, live[key]))
        f.flush()
    os.replace(tmp, p)
    return len(live)
''',
        'kv/store.py': '''from pathlib import Path
from kv.codec import encode_frame
from kv.wal import append_record, replay
from kv.compactor import compact


class KVStore:
    def __init__(self, path):
        self.path = Path(path)
        self._data = replay(self.path)

    def set(self, key, value):
        append_record(self.path, encode_frame('SET', key, value))
        self._data[key] = value

    def delete(self, key):
        append_record(self.path, encode_frame('DEL', key))
        self._data.pop(key, None)

    def get(self, key, default=None):
        return self._data.get(key, default)

    def compact(self):
        return compact(self.path)
''',
    },
}


class MediumDevTests(unittest.TestCase):
    def test_medium_dev_starters_fail_and_references_pass(self):
        tasks = json.loads(run.SUITES['medium-dev'].read_text(encoding='utf-8'))
        self.assertEqual(len(tasks), 4)
        self.assertTrue(all(t['split'] == 'dev' for t in tasks))
        with tempfile.TemporaryDirectory() as folder:
            env = run.clean_env(folder)
            for task in tasks:
                work = Path(folder) / task['id']
                work.mkdir()
                snap = run.prepare(work, task)
                # Starter must fail independent grader
                self.assertEqual(run.grade(work, task, snap, env), 'grade_failed', task['id'])
                # Reference must pass with zero scope violation
                for rel, content in MEDIUM_REFERENCES[task['id']].items():
                    (work / rel).write_text(content, encoding='utf-8')
                self.assertEqual(run.grade(work, task, snap, env), 'pass', task['id'])
