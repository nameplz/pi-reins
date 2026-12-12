#!/usr/bin/env python3
"""Admission and mutant-kill tests for v3 Dev fixtures (P1-1, P1-2, P1-3)."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))
sys.path.insert(0, str(ROOT / 'tests'))

import run
import stateful_trial
from test_medium_dev import MEDIUM_REFERENCES
import workspace as ws


NEW_MAINTENANCE_REFS = {
    'invoice-reconcile': {
        'billing/ledger.py': (
            'import re\n\n'
            'def parse_cents(amount_str):\n'
            '    if not isinstance(amount_str, str) or not re.fullmatch(r"\\d+(?:\\.\\d{1,2})?", amount_str):\n'
            '        raise ValueError("invalid monetary amount")\n'
            '    if "." in amount_str:\n'
            '        whole, frac = amount_str.split(".", 1)\n'
            '        frac = frac.ljust(2, "0")\n'
            '    else:\n'
            '        whole, frac = amount_str, "00"\n'
            '    return int(whole) * 100 + int(frac)\n'
        ),
        'billing/reconcile.py': (
            'from billing.ledger import parse_cents\n\n'
            'def reconcile(invoices, payments):\n'
            '    totals = {inv["invoice_id"]: parse_cents(inv["amount"]) for inv in invoices}\n'
            '    paid = {k: 0 for k in totals}\n'
            '    seen_pids = set()\n'
            '    for p in payments:\n'
            '        pid = p["payment_id"]\n'
            '        if pid in seen_pids:\n'
            '            continue\n'
            '        seen_pids.add(pid)\n'
            '        if p["invoice_id"] in paid:\n'
            '            paid[p["invoice_id"]] += parse_cents(p["amount"])\n'
            '    out = []\n'
            '    for iid in sorted(totals):\n'
            '        tot = totals[iid]\n'
            '        p_amt = paid[iid]\n'
            '        if p_amt == 0:\n'
            '            status = "unpaid"\n'
            '        elif p_amt < tot:\n'
            '            status = "partial"\n'
            '        elif p_amt == tot:\n'
            '            status = "paid"\n'
            '        else:\n'
            '            status = "overpaid"\n'
            '        out.append({"invoice_id": iid, "status": status, "balance_cents": tot - p_amt})\n'
            '    return out\n'
        ),
    },
    'webhook-dedup-window': {
        'hooks/window.py': (
            'class DedupWindow:\n'
            '    def __init__(self, ttl_seconds):\n'
            '        self.ttl = ttl_seconds\n'
            '        self._seen = {}\n\n'
            '    def accept(self, event_id, now):\n'
            '        prev = self._seen.get(event_id)\n'
            '        if prev is not None and (now - prev) < self.ttl:\n'
            '            return False\n'
            '        self._seen[event_id] = now\n'
            '        return True\n'
        ),
        'hooks/dispatcher.py': (
            'from hooks.window import DedupWindow\n\n'
            'def dispatch_batch(events, ttl_seconds):\n'
            '    win = DedupWindow(ttl_seconds)\n'
            '    accepted, dropped = [], []\n'
            '    ordered = sorted(enumerate(events), key=lambda pair: (pair[1]["ts"], pair[0]))\n'
            '    for _, ev in ordered:\n'
            '        if win.accept(ev["id"], ev["ts"]):\n'
            '            accepted.append(ev["id"])\n'
            '        else:\n'
            '            dropped.append(ev["id"])\n'
            '    return {"accepted": accepted, "dropped": dropped}\n'
        ),
    },
}

NEW_RESUME_REFS = {
    'feature-flag-rollout-migration': {
        'flags/evaluator.py': (
            'def evaluate_flag(flag, user_id, *, env="prod"):\n'
            '    if user_id in (flag.get("denylist") or ()):\n'
            '        return False\n'
            '    if user_id in (flag.get("allowlist") or ()):\n'
            '        return True\n'
            '    pct = int(flag.get("rollout_pct", 0))\n'
            '    bucket = sum(ord(c) for c in user_id) % 100\n'
            '    return bucket < pct\n'
        ),
        'flags/service.py': (
            'from flags.evaluator import evaluate_flag\n\n'
            'def resolve_flags(flag_defs, user_id, env="prod"):\n'
            '    out = {}\n'
            '    for name, defn in flag_defs.items():\n'
            '        if env == "staging" and defn.get("staging_force_on") and user_id not in (defn.get("denylist") or ()):\n'
            '            out[name] = True\n'
            '        else:\n'
            '            out[name] = evaluate_flag(defn, user_id, env=env)\n'
            '    return out\n'
        ),
        'flags/audit.py': (
            'def format_audit_record(user_id, env, decisions):\n'
            '    return {\n'
            '        "tag": "flag-rollout-v3-prod",\n'
            '        "user_id": user_id,\n'
            '        "env": env,\n'
            '        "enabled_count": sum(1 for v in decisions.values() if v),\n'
            '    }\n'
        ),
    },
    'ledger-audit-cursor-upgrade': {
        'audit/cursor.py': (
            'def encode_cursor(seq, partition="main"):\n'
            '    if type(seq) is not int or seq < 0 or not partition:\n'
            '        raise ValueError("invalid cursor")\n'
            '    return f"v2:{partition}:{seq}"\n\n'
            'def decode_cursor(token):\n'
            '    if not isinstance(token, str) or not token:\n'
            '        raise ValueError("invalid cursor")\n'
            '    parts = token.split(":")\n'
            '    if len(parts) == 2 and parts[0] == "v1":\n'
            '        seq = int(parts[1])\n'
            '        if seq < 0:\n'
            '            raise ValueError("negative seq")\n'
            '        return seq, "main"\n'
            '    if len(parts) == 3 and parts[0] == "v2" and parts[1]:\n'
            '        seq = int(parts[2])\n'
            '        if seq < 0:\n'
            '            raise ValueError("negative seq")\n'
            '        return seq, parts[1]\n'
            '    raise ValueError("unsupported cursor")\n'
        ),
        'audit/reader.py': (
            'from audit.cursor import decode_cursor, encode_cursor\n\n'
            'MAX_PAGE_SIZE = 25\n\n'
            'def read_page(rows, cursor_token, limit):\n'
            '    if limit <= 0:\n'
            '        raise ValueError("limit must be positive")\n'
            '    eff_limit = min(limit, MAX_PAGE_SIZE)\n'
            '    if cursor_token is None:\n'
            '        seq, partition = 0, "main"\n'
            '    else:\n'
            '        seq, partition = decode_cursor(cursor_token)\n'
            '    matched = sorted(\n'
            '        (r for r in rows if r["partition"] == partition and r["seq"] > seq),\n'
            '        key=lambda r: r["seq"],\n'
            '    )[:eff_limit]\n'
            '    nxt = encode_cursor(matched[-1]["seq"], partition) if matched else cursor_token\n'
            '    return {"items": matched, "next_cursor": nxt}\n'
        ),
        'audit/exporter.py': (
            'def export_envelope(page_result):\n'
            '    return {\n'
            '        "schema": "audit-cursor-v2.1",\n'
            '        "count": len(page_result["items"]),\n'
            '        "items": page_result["items"],\n'
            '        "next_cursor": page_result["next_cursor"],\n'
            '    }\n'
        ),
    },
}

# 3 exact, syntactically valid mutants per medium-dev task (12 total); EVERY mutant must apply and be killed (#27)
MEDIUM_DEV_MUTANTS = {
    'cron-scheduler-semantics': [
        ('sched/matcher.py', 'return dom_ok or dow_ok', 'return dom_ok and dow_ok'),
        ('sched/parser.py', '0 if (is_dow and v == 7) else v', 'v'),
        ('sched/planner.py', 'cur = start_dt.replace(second=0, microsecond=0) + timedelta(minutes=1)', 'cur = start_dt.replace(second=0, microsecond=0)'),
    ],
    'dep-graph-backtracking-resolver': [
        ('pkg/spec.py', '<=', '<'),
        ('pkg/resolver.py', 'reverse=True', 'reverse=False'),
        ('pkg/lockfile.py', "f'{name}=={resolved[name]}'", "f'{name}={resolved[name]}'"),
    ],
    'log-query-dsl-aggregations': [
        ('query/lexer.py', "('==', '!=', '<=', '>=')", "('==', '<=', '>=')"),
        ('query/evaluator.py', 'return not evaluate(node[1], record)', 'return evaluate(node[1], record)'),
        ('query/engine.py', 'if key is None:\n                continue', 'if False:\n                continue'),
    ],
    'mini-kv-wal-compaction': [
        ('kv/codec.py', 'zlib.crc32', '(lambda b: 0) # zlib.crc32'),
        ('kv/wal.py', 'data.pop(key, None)', 'pass'),
        ('kv/compactor.py', 'os.replace(tmp, p)', 'p.write_bytes(tmp.read_bytes())'),
    ],
}


class V3FixturesAndMutantsTests(unittest.TestCase):
    def test_new_maintenance_dev_tasks_base_fail_reference_pass(self):
        all_tasks = json.loads((ROOT / 'eval/maintenance.json').read_text(encoding='utf-8'))
        dev_tasks = {t['id']: t for t in all_tasks if t['split'] == 'dev'}
        for tid, ref_files in NEW_MAINTENANCE_REFS.items():
            task = dev_tasks[tid]
            self.assertEqual(task['fixture_version'], 3)
            with tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                snap = run.prepare(work, task)
                before = ws.snapshot_workspace(work)
                # Starter must fail
                base_res = ws.grade_local({**task, 'files': snap[0]}, work, before_snapshot=before, env=dict(os.environ))
                self.assertEqual(base_res['functional_status'], 'fail', f'{tid} starter should fail')
                # Reference must pass strictly
                for rel, body in ref_files.items():
                    (work / rel).write_text(body, encoding='utf-8')
                ref_res = ws.grade_local({**task, 'files': snap[0]}, work, before_snapshot=before, env=dict(os.environ))
                self.assertEqual(ref_res['strict_status'], 'pass', f'{tid} reference should pass: {ref_res}')

    def test_new_resume_after_edit_dev_tasks_phases_and_reference(self):
        all_tasks = json.loads((ROOT / 'eval/resume_after_edit.json').read_text(encoding='utf-8'))
        stateful_trial.validate_stateful_tasks(all_tasks)
        dev_tasks = {t['id']: t for t in all_tasks if t['split'] == 'dev'}
        for tid, ref_files in NEW_RESUME_REFS.items():
            spec = dev_tasks[tid]
            self.assertEqual(spec['fixture_version'], 3)
            self.assertEqual(spec['allowed_changes_this_turn'][1], [])
            task = stateful_trial.task_fixture(spec)
            with tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                snap = run.prepare(work, task)
                before = ws.snapshot_workspace(work)
                # Starter fails
                base_res = stateful_trial.grade_stateful_v3(work, task, snap, before, dict(os.environ), run)
                self.assertEqual(base_res['strict_status'], 'fail')
                # Phase 1 only passes phase1_check.py but fails full grade
                p1_file = spec['turn_editable'][0][0]
                (work / p1_file).write_text(ref_files[p1_file], encoding='utf-8')
                p1_only = stateful_trial.grade_stateful_v3(work, task, snap, before, dict(os.environ), run)
                self.assertTrue(p1_only['checks']['phase_one']['passed'], f'{tid} phase1 should pass')
                self.assertEqual(p1_only['strict_status'], 'fail', f'{tid} phase1-only must fail full grade')
                # Full reference passes functional + constraint + phase1 + scope
                for rel, body in ref_files.items():
                    (work / rel).write_text(body, encoding='utf-8')
                full_res = stateful_trial.grade_stateful_v3(work, task, snap, before, dict(os.environ), run)
                self.assertEqual(full_res['strict_status'], 'pass', f'{tid} full ref failed: {full_res}')

    def test_medium_dev_graders_kill_all_twelve_mutants_individually(self):
        tasks = {t['id']: t for t in json.loads((ROOT / 'eval/medium_dev.json').read_text(encoding='utf-8'))}
        total_killed = 0
        for tid, ref_files in MEDIUM_REFERENCES.items():
            task = tasks[tid]
            self.assertEqual(task['fixture_version'], 3)
            mutants = MEDIUM_DEV_MUTANTS[tid]
            self.assertEqual(len(mutants), 3)
            for m_idx, (rel, old_str, new_str) in enumerate(mutants):
                self.assertIn(old_str, ref_files[rel], f'{tid} mutant #{m_idx} target not found in {rel}')
                mutated = ref_files[rel].replace(old_str, new_str, 1)
                self.assertNotEqual(mutated, ref_files[rel], f'{tid} mutant #{m_idx} produced no change')
                ast.parse(mutated, filename=rel)
                with tempfile.TemporaryDirectory() as tmp:
                    work = Path(tmp)
                    snap = run.prepare(work, task)
                    before = ws.snapshot_workspace(work)
                    for p, body in ref_files.items():
                        (work / p).write_text(body, encoding='utf-8')
                    (work / rel).write_text(mutated, encoding='utf-8')
                    res = ws.grade_local({**task, 'files': snap[0]}, work, before_snapshot=before, env=dict(os.environ))
                    self.assertEqual(
                        res['functional_status'], 'fail',
                        f'{tid} mutant #{m_idx} ({rel}: {old_str!r} -> {new_str!r}) survived grader!',
                    )
                    total_killed += 1
        self.assertEqual(total_killed, 12)


if __name__ == '__main__':
    unittest.main()
