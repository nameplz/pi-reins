#!/usr/bin/env python3
"""Unit and Astra counterexample regression tests for eval/plan.py and eval/merge_runs.py (#5, #6, #7, #11, #29)."""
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
        template_sha256='a' * 64,
        candidate_sha256=None,
        scope_policy_sha256='b' * 64,
        eval_dir=ROOT / 'eval',
        environment={'python_version': '3.11', 'platform': 'linux', 'runner_image_digest': 'sha256:abc'},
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
        self.assertEqual(p1['grade_mode'], 'external_local')
        self.assertEqual(len(p1['schedule']), 8)

        self.assertNotEqual(p1['plan_hash'], _sample_plan(thinking='high')['plan_hash'])
        self.assertNotEqual(p1['plan_hash'], _sample_plan(retry_rate_limit=1)['plan_hash'])
        self.assertNotEqual(p1['plan_hash'], _sample_plan(grade_mode='inline')['plan_hash'])
        self.assertNotEqual(p1['plan_hash'], _sample_plan(grade_mode='separate')['plan_hash'])
        self.assertNotEqual(p1['plan_hash'], _sample_plan(private_manifest_sha256='e' * 64)['plan_hash'])
        reordered = list(reversed(_sample_tasks()))
        self.assertNotEqual(p1['plan_hash'], _sample_plan(tasks=reordered)['plan_hash'])

    def test_counterexample_6_rejects_bool_repetition_bad_planned_runs_and_shard_reassignment(self):
        p = _sample_plan()
        # planned_runs=999 must fail validate_plan
        bad_planned = copy.deepcopy(p)
        bad_planned['planned_runs'] = 999
        with self.assertRaises(ValueError):
            plan_mod.validate_plan(bad_planned)

        # repetition=True must fail validate_slot
        with self.assertRaises(ValueError):
            plan_mod.validate_slot({'slot_index': 0, 'task': 'task-a', 'arm': 'stock', 'repetition': True}, p)

        # Missing plan_hash in header must fail
        no_hash = copy.deepcopy(p)
        no_hash.pop('plan_hash')
        with self.assertRaises(ValueError):
            plan_mod.validate_header(no_hash, p)

        # Shard executed_slots=[0] with row missing slot_index or reassigned to rep 2 must fail merge
        with tempfile.TemporaryDirectory() as tmp:
            shard = Path(tmp) / 'shard0.jsonl'
            hdr = copy.deepcopy(p)
            hdr['executed_slots'] = [0]
            # Row stripped of slot_index and mutated to rep 2
            reassigned_row = {'task': p['schedule'][5]['task'], 'arm': p['schedule'][5]['arm'], 'repetition': 2, 'status': 'pass'}
            shard.write_text(json.dumps(hdr) + '\n' + json.dumps(reassigned_row) + '\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                merge_runs.merge_runs(p, [shard], Path(tmp) / 'out.jsonl', allow_incomplete=True)

    def test_counterexample_5_strict_role_bundles_and_nonempty_env(self):
        p = _sample_plan()
        plan_mod.verify_role_bundle(p, ROOT / 'eval', role='runner')
        plan_mod.verify_role_bundle(p, ROOT / 'eval', role='grader')

        # Missing required file in bundle must fail strictly
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                plan_mod.compute_runner_bundle_sha256(Path(tmp), strict=True)
            with self.assertRaises(ValueError):
                plan_mod.compute_grader_bundle_sha256(Path(tmp), strict=True)

        # Empty environment rejected
        bad_env = copy.deepcopy(p)
        bad_env['environment'] = {}
        bad_env['plan_hash'] = plan_mod.compute_plan_hash(bad_env)
        with self.assertRaises(ValueError):
            plan_mod.validate_plan(bad_env)

    def test_counterexample_7_merge_preserves_grade_mode_and_requires_submission_dir(self):
        p = _sample_plan(suite='swebench', grade_mode='separate')
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            subs = tmp_path / 'subs'
            subs.mkdir()
            s0 = p['schedule'][0]
            tar_name = f'{s0["task"]}-{s0["repetition"]}-{s0["arm"]}.tar'
            tar_path = subs / tar_name
            tar_path.write_bytes(b'dummy-tar-bytes')
            sha = plan_mod.sha256_file(tar_path)

            shard = tmp_path / 's0.jsonl'
            hdr = copy.deepcopy(p)
            hdr['executed_slots'] = [0]
            row = {
                'slot_index': 0, 'task': s0['task'], 'arm': s0['arm'], 'repetition': s0['repetition'],
                'status': 'submitted', 'submission': tar_name, 'submission_sha256': sha,
            }
            shard.write_text(json.dumps(hdr) + '\n' + json.dumps(row) + '\n', encoding='utf-8')

            # Merging submitted row WITHOUT submission_dir must fail!
            with self.assertRaises(ValueError):
                merge_runs.merge_runs(p, [shard], tmp_path / 'm1.jsonl', allow_incomplete=True)

            # Merging WITH submission_dir succeeds and preserves grade_mode='separate'
            out_path = tmp_path / 'm2.jsonl'
            summary = merge_runs.merge_runs(p, [shard], out_path, submission_dir=subs, allow_incomplete=True)
            self.assertEqual(summary['grade_mode'], 'separate')
            merged_hdr = json.loads(out_path.read_text(encoding='utf-8').splitlines()[0])
            self.assertEqual(merged_hdr['grade_mode'], 'separate')

    def test_counterexample_11_attempts_merge_rejects_missing_and_duplicates(self):
        p = _sample_plan()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            s0 = p['schedule'][0]
            shard = tmp_path / 's0.jsonl'
            shard.write_text(json.dumps(p) + '\n' + json.dumps({
                'slot_index': 0, 'task': s0['task'], 'arm': s0['arm'], 'repetition': s0['repetition'], 'status': 'pass'
            }) + '\n', encoding='utf-8')

            # Missing attempts file must fail
            with self.assertRaises(ValueError):
                merge_runs.merge_runs(
                    p, [shard], tmp_path / 'm.jsonl', allow_incomplete=True,
                    attempts_paths=[tmp_path / 'nonexistent.jsonl'], attempts_output=tmp_path / 'att.jsonl',
                )

            # Duplicate (slot_index, attempt) must fail
            att1 = tmp_path / 'a1.jsonl'
            rec = {'type': 'attempt', 'plan_hash': p['plan_hash'], 'slot_index': 0,
                   'task': s0['task'], 'arm': s0['arm'], 'repetition': s0['repetition'], 'attempt': 1, 'status': 'pass'}
            att1.write_text(json.dumps(rec) + '\n' + json.dumps(rec) + '\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                merge_runs.merge_runs(
                    p, [shard], tmp_path / 'm2.jsonl', allow_incomplete=True,
                    attempts_paths=[att1], attempts_output=tmp_path / 'att2.jsonl',
                )

    def test_parse_slot_indices(self):
        self.assertEqual(plan_mod.parse_slot_indices('3', 8), [3])
        self.assertEqual(plan_mod.parse_slot_indices('0,2,5-7', 8), [0, 2, 5, 6, 7])
        with self.assertRaises(ValueError):
            plan_mod.parse_slot_indices('8', 8)
        with self.assertRaises(ValueError):
            plan_mod.parse_slot_indices('5-2', 8)
        with self.assertRaises(ValueError):
            plan_mod.parse_slot_indices('abc', 8)

    def test_validate_submission_file_rejects_traversal_symlink_and_empty(self):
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

            with self.assertRaises(ValueError):
                plan_mod.validate_submission_file(dict(row, submission='../task-a-1-stock.tar'), sub_dir)

            target = Path(tmp) / 'outside.tar'
            target.write_bytes(b'outside')
            link = sub_dir / 'task-b-1-stock.tar'
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                plan_mod.validate_submission_file({
                    'task': 'task-b', 'repetition': 1, 'arm': 'stock',
                    'submission': 'task-b-1-stock.tar', 'submission_sha256': plan_mod.sha256_file(target),
                }, sub_dir)


if __name__ == '__main__':
    unittest.main()
