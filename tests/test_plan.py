#!/usr/bin/env python3
"""Unit tests for eval/plan.py and eval/merge_runs.py (P0-2)."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import merge_runs
import plan as plan_mod


def _sample_tasks():
    return [
        {'id': 'task-a', 'prompt': 'Fix A', 'editable': ['a.py'], 'files': {'a.py': 'x=1\n'}},
        {'id': 'task-b', 'prompt': 'Fix B', 'editable': ['b.py'], 'files': {'b.py': 'y=2\n'}},
    ]


def _sample_plan(**overrides):
    kwargs = dict(
        pi_version='1.9.1',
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
        tasks=_sample_tasks(),
        fixtures_sha256='f' * 64,
        template_sha256='t' * 64,
        candidate_sha256=None,
        scope_policy_sha256='s' * 64,
        eval_dir=ROOT / 'eval',
        environment={'image_digest': 'sha256:abc'},
        stock_only=False,
        candidate='codex',
    )
    kwargs.update(overrides)
    return plan_mod.build_plan(**kwargs)


class PlanAndMergeTests(unittest.TestCase):
    def test_plan_hash_determinism_and_sensitivity(self):
        p1 = _sample_plan()
        p2 = _sample_plan()
        self.assertEqual(p1['plan_hash'], p2['plan_hash'])
        self.assertEqual(p1['plan_schema'], 1)
        self.assertEqual(p1['metrics_schema'], 3)
        self.assertEqual(len(p1['schedule']), 8)

        # Changing effort, prompt, task order, retry policy, or runner bundle changes plan_hash
        self.assertNotEqual(p1['plan_hash'], _sample_plan(thinking='high')['plan_hash'])
        self.assertNotEqual(p1['plan_hash'], _sample_plan(retry_rate_limit=1)['plan_hash'])
        reordered = list(reversed(_sample_tasks()))
        self.assertNotEqual(p1['plan_hash'], _sample_plan(tasks=reordered)['plan_hash'])
        mutated = _sample_tasks()
        mutated[0]['prompt'] = 'Fix A differently'
        self.assertNotEqual(p1['plan_hash'], _sample_plan(tasks=mutated)['plan_hash'])

    def test_validate_plan_and_header_recalculate_hash(self):
        p = _sample_plan()
        plan_mod.validate_plan(p)

        # Mutating a canonical field without updating stored plan_hash MUST fail
        tampered = copy.deepcopy(p)
        tampered['thinking'] = 'low'
        with self.assertRaises(ValueError):
            plan_mod.validate_plan(tampered)
        with self.assertRaises(ValueError):
            plan_mod.validate_header(tampered, p)

        # Shard header with extra non-hash metadata (executed_slots) still validates!
        shard_header = copy.deepcopy(p)
        shard_header['executed_slots'] = [2, 3]
        plan_mod.validate_header(shard_header, p)

    def test_parse_slot_indices(self):
        self.assertEqual(plan_mod.parse_slot_indices('3', 8), [3])
        self.assertEqual(plan_mod.parse_slot_indices('0,2,5-7', 8), [0, 2, 5, 6, 7])
        with self.assertRaises(ValueError):
            plan_mod.parse_slot_indices('8', 8)
        with self.assertRaises(ValueError):
            plan_mod.parse_slot_indices('5-2', 8)
        with self.assertRaises(ValueError):
            plan_mod.parse_slot_indices('abc', 8)

    def test_merge_runs_happy_path_and_guards(self):
        p = _sample_plan()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            part1 = tmp_path / 'part1.jsonl'
            part2 = tmp_path / 'part2.jsonl'
            merged = tmp_path / 'merged.jsonl'

            def write_part(path, slots):
                lines = [json.dumps(p)]
                for s in slots:
                    lines.append(json.dumps({
                        'slot_index': s['slot_index'],
                        'task': s['task'],
                        'arm': s['arm'],
                        'repetition': s['repetition'],
                        'status': 'pass',
                    }))
                path.write_text('\n'.join(lines) + '\n', encoding='utf-8')

            # Deliberately split out-of-order across shards
            write_part(part1, [p['schedule'][4], p['schedule'][1], p['schedule'][0], p['schedule'][7]])
            write_part(part2, [p['schedule'][2], p['schedule'][3], p['schedule'][5], p['schedule'][6]])

            summary = merge_runs.merge_runs(p, [part1, part2], merged)
            self.assertTrue(summary['complete'])
            self.assertEqual(summary['merged_slots'], 8)
            rows = [json.loads(line) for line in merged.read_text(encoding='utf-8').splitlines()[1:]]
            self.assertEqual([r['slot_index'] for r in rows], list(range(8)))

            # Missing slots rejected unless allow_incomplete=True
            with self.assertRaises(ValueError):
                merge_runs.merge_runs(p, [part1], tmp_path / 'incomplete.jsonl')
            inc = merge_runs.merge_runs(p, [part1], tmp_path / 'incomplete.jsonl', allow_incomplete=True)
            self.assertFalse(inc['complete'])
            self.assertEqual(inc['missing_slots'], [2, 3, 5, 6])

            # Duplicate slot rejected
            dup = tmp_path / 'dup.jsonl'
            write_part(dup, [p['schedule'][0]])
            with self.assertRaises(ValueError):
                merge_runs.merge_runs(p, [part1, dup], tmp_path / 'dup_out.jsonl', allow_incomplete=True)

            # Out-of-plan slot rejected
            bad = tmp_path / 'bad.jsonl'
            bad.write_text(
                json.dumps(p) + '\n' + json.dumps({
                    'slot_index': 0, 'task': 'unknown-task', 'arm': 'stock', 'repetition': 1, 'status': 'pass'
                }) + '\n',
                encoding='utf-8',
            )
            with self.assertRaises(ValueError):
                merge_runs.merge_runs(p, [bad], tmp_path / 'bad_out.jsonl', allow_incomplete=True)

    def test_validate_submission_file_rejects_traversal_and_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub_dir = Path(tmp) / 'subs'
            sub_dir.mkdir()
            valid_file = sub_dir / 'task-a-1-stock.tar'
            valid_file.write_bytes(b'tar-content')
            valid_sha = plan_mod.sha256_file(valid_file)
            row = {
                'task': 'task-a', 'repetition': 1, 'arm': 'stock',
                'submission': 'task-a-1-stock.tar', 'submission_sha256': valid_sha,
            }
            self.assertEqual(plan_mod.validate_submission_file(row, sub_dir), valid_file)

            # Traversal rejected
            bad_row = dict(row, submission='../task-a-1-stock.tar')
            with self.assertRaises(ValueError):
                plan_mod.validate_submission_file(bad_row, sub_dir)

            # Symlink rejected
            target = Path(tmp) / 'outside.tar'
            target.write_bytes(b'outside')
            link = sub_dir / 'task-b-1-stock.tar'
            link.symlink_to(target)
            link_row = {
                'task': 'task-b', 'repetition': 1, 'arm': 'stock',
                'submission': 'task-b-1-stock.tar', 'submission_sha256': plan_mod.sha256_file(target),
            }
            with self.assertRaises(ValueError):
                plan_mod.validate_submission_file(link_row, sub_dir)


if __name__ == '__main__':
    unittest.main()
