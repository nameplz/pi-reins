#!/usr/bin/env python3
"""Unit and Astra counterexample tests for hardened --resume validation, LF bytes, and quarantine (#6, #13)."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import plan as plan_mod
import run


def _make_header_and_schedule():
    tasks = [
        {'id': 't1', 'prompt': 'p1', 'editable': ['a.py'], 'files': {'a.py': 'x=1\n'}},
        {'id': 't2', 'prompt': 'p2', 'editable': ['b.py'], 'files': {'b.py': 'y=2\n'}},
    ]
    header = plan_mod.build_plan(
        pi_version='1.9.1', codex_version='codex-cli 0.174.0',
        model='openai-codex/gpt-6.2-sol', thinking='medium',
        suite='medium-dev', split='dev', repeats=1,
        seconds_per_invocation=120, trial_seconds=None,
        retry_rate_limit=0, rate_limit_wait=60,
        arms=['stock', 'codex'], force_compact=None,
        tasks=tasks, fixtures_sha256='f' * 64, template_sha256='a' * 64,
        candidate_sha256=None, scope_policy_sha256='b' * 64,
        eval_dir=ROOT / 'eval', stock_only=False, candidate='codex',
    )
    tasks_by_id = {t['id']: t for t in tasks}
    scheduled = [(tasks_by_id[s['task']], s['arm'], s['repetition']) for s in header['schedule']]
    return header, scheduled


class ResumeHardeningTests(unittest.TestCase):
    def test_recalculates_plan_hash_and_rejects_tampered_or_missing_hash(self):
        header, scheduled = _make_header_and_schedule()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'run.jsonl'
            tampered = copy.deepcopy(header)
            tampered['thinking'] = 'high'
            p.write_text(json.dumps(tampered) + '\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                run.load_resumable_state(p, header, scheduled)

            no_hash = copy.deepcopy(header)
            no_hash.pop('plan_hash')
            p.write_text(json.dumps(no_hash) + '\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                run.load_resumable_state(p, header, scheduled)

    def test_counterexample_6_and_13_rejects_bad_slot_index_and_unknown_status(self):
        header, scheduled = _make_header_and_schedule()
        t0, arm0, rep0 = scheduled[0]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'run.jsonl'
            # Wrong slot_index=99 must be rejected!
            rows = [header, {'slot_index': 99, 'task': t0['id'], 'arm': arm0, 'repetition': rep0, 'status': 'pass'}]
            p.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                run.load_resumable_state(p, header, scheduled)

            # Unknown status must be rejected!
            rows2 = [header, {'slot_index': 0, 'task': t0['id'], 'arm': arm0, 'repetition': rep0, 'status': 'mystery_status'}]
            p.write_text('\n'.join(json.dumps(r) for r in rows2) + '\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                run.load_resumable_state(p, header, scheduled)

    def test_preserves_timeout_and_rejects_duplicate_and_out_of_plan(self):
        header, scheduled = _make_header_and_schedule()
        t0, arm0, rep0 = scheduled[0]
        t1, arm1, rep1 = scheduled[1]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'run.jsonl'
            rows = [
                header,
                {'slot_index': 0, 'task': t0['id'], 'arm': arm0, 'repetition': rep0, 'status': 'timeout'},
                {'slot_index': 1, 'task': t1['id'], 'arm': arm1, 'repetition': rep1, 'status': 'rate_limited'},
            ]
            p.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')
            preserved, remaining = run.load_resumable_state(p, header, scheduled)
            self.assertEqual(len(preserved), 1)
            self.assertEqual(preserved[0]['status'], 'timeout')
            self.assertEqual(len(remaining), 3)

            dup_rows = rows + [{'slot_index': 0, 'task': t0['id'], 'arm': arm0, 'repetition': rep0, 'status': 'pass'}]
            p.write_text('\n'.join(json.dumps(r) for r in dup_rows) + '\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                run.load_resumable_state(p, header, scheduled)

            oop_rows = [header, {'slot_index': 0, 'task': 'ghost', 'arm': 'stock', 'repetition': 1, 'status': 'pass'}]
            p.write_text('\n'.join(json.dumps(r) for r in oop_rows) + '\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                run.load_resumable_state(p, header, scheduled)

    def test_truncated_utf8_tail_recovers_on_raw_bytes_without_dropping_valid_line(self):
        header, scheduled = _make_header_and_schedule()
        t0, arm0, rep0 = scheduled[0]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'trunc.jsonl'
            valid_prefix = (
                json.dumps(header).encode('utf-8') + b'\n'
                + json.dumps({'slot_index': 0, 'task': t0['id'], 'arm': arm0, 'repetition': rep0, 'status': 'pass'}).encode('utf-8') + b'\n'
            )
            # Trailing invalid partial UTF-8 sequence without LF
            p.write_bytes(valid_prefix + b'{"task":"\xe2\x82')
            with self.assertRaises(ValueError):
                run.load_resumable_state(p, header, scheduled, recover_truncated_tail=False)
            preserved, remaining = run.load_resumable_state(p, header, scheduled, recover_truncated_tail=True)
            self.assertEqual(len(preserved), 1)
            self.assertEqual(len(remaining), 3)

    def test_corrupt_tar_preserved_by_default_and_quarantined_when_requested(self):
        header, scheduled = _make_header_and_schedule()
        t0, arm0, rep0 = scheduled[0]
        with tempfile.TemporaryDirectory() as tmp:
            subs = Path(tmp) / 'subs'
            subs.mkdir()
            corrupt = subs / f'{t0["id"]}-{rep0}-{arm0}.tar'
            corrupt.write_bytes(b'corrupt-data')
            p = Path(tmp) / 'run.jsonl'
            rows = [
                header,
                {
                    'slot_index': 0, 'task': t0['id'], 'arm': arm0, 'repetition': rep0,
                    'status': 'submitted', 'submission': corrupt.name, 'submission_sha256': 'a' * 64,
                },
            ]
            p.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')
            # Default: not deleted
            preserved, remaining = run.load_resumable_state(p, header, scheduled, submission_dir=subs)
            self.assertEqual(len(preserved), 0)
            self.assertEqual(len(remaining), 4)
            self.assertTrue(corrupt.exists())

            # With quarantine_corrupt=True: moved to .quarantine/ so pack() can recreate cleanly
            preserved2, remaining2 = run.load_resumable_state(
                p, header, scheduled, submission_dir=subs, quarantine_corrupt=True,
            )
            self.assertEqual(len(preserved2), 0)
            self.assertFalse(corrupt.exists())
            self.assertEqual(len(list((subs / '.quarantine').glob('*.corrupt.*'))), 1)


if __name__ == '__main__':
    unittest.main()
