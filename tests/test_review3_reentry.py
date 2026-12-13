#!/usr/bin/env python3
"""Regression tests for all 4 Astra 3rd-review re-entry criteria (#4, #5, #6, #9, #10, #11, #12, #13, #14, #26, #27, #29)."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import export_submission
import external_grade
import external_trial
import grade_external_batch
import local_grade
import merge_runs
import plan as plan_mod
import report as report_mod
import run as run_mod
import stateful_trial
import telemetry
import workspace as ws


def _pi_ok_bytes(session_id: str = 's-ok') -> bytes:
    usage = {'input': 40, 'output': 10, 'cacheRead': 0, 'cacheWrite': 0, 'totalTokens': 50}
    records = [
        {'type': 'session', 'id': session_id},
        {'type': 'message_end', 'message': {'role': 'assistant', 'usage': usage, 'stopReason': 'stop'}},
        {'type': 'agent_settled', 'aborted': False},
    ]
    return b''.join((json.dumps(r) + '\n').encode('utf-8') for r in records)


def _write_fake_pi_for_files(script_path: Path, edits_by_turn: list[dict[str, str]], call_log: Path) -> None:
    """Write a stub Pi CLI that applies edits_by_turn[turn_idx] and records each invocation."""
    edits_json = json.dumps(edits_by_turn)
    script = f'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if '--version' in args:
    print('{run_mod.VERSION}')
    sys.exit(0)
if args[:2] == ['auth', 'check']:
    print(json.dumps({{'authType': 'oauth', 'status': 'ready'}}))
    sys.exit(0)
if '--list-models' in args:
    print('openai-codex gpt-6.2-sol')
    sys.exit(0)

call_log = Path({str(call_log)!r})
count = len(call_log.read_text().splitlines()) if call_log.exists() else 0
with call_log.open('a', encoding='utf-8') as f:
    f.write(f'call-{{count}}\\n')

edits = json.loads({edits_json!r})
turn_file = Path('.stub_turn')
t_idx = int(turn_file.read_text()) if turn_file.exists() else 0
turn_file.write_text(str(t_idx + 1))
if t_idx < len(edits):
    for rel, content in edits[t_idx].items():
        p = Path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding='utf-8')
turn_file.unlink(missing_ok=True)

usage = {{'input': 40, 'output': 10, 'cacheRead': 0, 'cacheWrite': 0, 'totalTokens': 50}}
for rec in (
    {{'type': 'session', 'id': 'stub-sess'}},
    {{'type': 'message_end', 'message': {{'role': 'assistant', 'usage': usage, 'stopReason': 'stop'}}}},
    {{'type': 'agent_settled', 'aborted': False}},
):
    print(json.dumps(rec))
'''
    script_path.write_text(script, encoding='utf-8')
    script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR)


class Review3ReentryTests(unittest.TestCase):
    def test_public_runner_submit_and_local_grade_roundtrip(self):
        """#4/#5/#27/#12: Public runner emits submitted tar; unauth local_grade passes reference and fails max(s) mutant."""
        from tests import test_medium_dev
        pub_med = json.loads((ROOT / 'eval/public/medium_dev.json').read_text(encoding='utf-8'))
        priv_med = json.loads((ROOT / 'eval/medium_dev.json').read_text(encoding='utf-8'))
        pub_log = next(t for t in pub_med if t['id'] == 'log-query-dsl-aggregations')
        priv_log = next(t for t in priv_med if t['id'] == 'log-query-dsl-aggregations')
        self.assertNotIn('grade', pub_log)

        ref_files = copy.deepcopy(test_medium_dev.MEDIUM_REFERENCES['log-query-dsl-aggregations'])
        mutant_files = copy.deepcopy(ref_files)
        self.assertIn('s[math.ceil(0.95 * len(s)) - 1]', mutant_files['query/engine.py'])
        mutant_files['query/engine.py'] = mutant_files['query/engine.py'].replace(
            's[math.ceil(0.95 * len(s)) - 1]', 'max(s)'
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scratch = root / 'scratch'
            scratch.mkdir()
            subs = root / 'subs'
            subs.mkdir()
            agent = root / 'agent'
            agent.mkdir()

            def _fake_capture_factory(file_map, *, codex=False):
                def _fake_capture(argv, cwd, env, seconds, **_kw):
                    for rel, content in file_map.items():
                        (Path(cwd) / rel).write_text(content, encoding='utf-8')
                    if codex:
                        raw = b''.join((json.dumps(r) + '\n').encode('utf-8') for r in (
                            {'type': 'thread.started', 'thread_id': 'th-med'},
                            {'type': 'turn.started'},
                            {'type': 'item.completed', 'item': {'id': 'm1', 'type': 'agent_message', 'text': 'done'}},
                            {'type': 'turn.completed', 'usage': {'input_tokens': 50, 'cached_input_tokens': 0, 'output_tokens': 10}},
                        ))
                    else:
                        raw = _pi_ok_bytes('s-med')
                    return telemetry.CommandResult(
                        outcome='exited', exit_code=0, raw_lines=raw.splitlines(),
                        line_timestamps=[0.1, 0.2, 0.3, 0.4][:len(raw.splitlines())], captured_bytes=len(raw),
                        started_at=0.0, ended_at=0.4,
                    )
                return _fake_capture

            # 1. Public runner with submission_dir -> submitted (NOT pass!) for BOTH reference and max(s) mutant
            with patch.object(run_mod, 'command_capture', side_effect=_fake_capture_factory(ref_files)):
                row_ref = run_mod.run_one(
                    'pi', agent, 'openai-codex/gpt-6.2-sol', 'medium', 60,
                    pub_log, 'stock', 1, scratch, os.environ.copy(), slot_index=0, submission_dir=subs,
                )
            self.assertEqual(row_ref['status'], 'submitted')
            self.assertEqual(row_ref['strict_status'], 'ungradable')
            self.assertTrue((subs / row_ref['submission']).is_file())

            with patch.object(run_mod, 'command_capture', side_effect=_fake_capture_factory(mutant_files, codex=True)):
                row_mut = run_mod.run_one(
                    'pi', agent, 'openai-codex/gpt-6.2-sol', 'medium', 60,
                    pub_log, 'codex', 1, scratch, os.environ.copy(), codex_bin='codex',
                    codex_env=os.environ.copy(), slot_index=1, submission_dir=subs,
                )
            self.assertEqual(row_mut['status'], 'submitted')
            self.assertEqual(row_mut['strict_status'], 'ungradable')

            # 2. Inline run_one without grade must NEVER return pass -> must return grader_invalid
            with patch.object(run_mod, 'command_capture', side_effect=_fake_capture_factory(mutant_files)):
                row_inline_bad = run_mod.run_one(
                    'pi', agent, 'openai-codex/gpt-6.2-sol', 'medium', 60,
                    pub_log, 'stock', 1, scratch, os.environ.copy(), slot_index=0, submission_dir=None,
                )
            self.assertEqual(row_inline_bad['status'], 'grader_invalid')
            self.assertEqual(row_inline_bad['strict_status'], 'ungradable')

            # 3. Unauthenticated local_grade.py grades both against private manifest + canonical plan
            plan_obj = plan_mod.build_plan(
                pi_version=run_mod.VERSION, codex_version='codex-cli 0.174.0',
                model='openai-codex/gpt-6.2-sol', thinking='medium',
                suite='medium-dev', split='dev', repeats=1,
                seconds_per_invocation=60, trial_seconds=None,
                retry_rate_limit=0, rate_limit_wait=60,
                arms=['stock', 'codex'], force_compact=None,
                tasks=[pub_log],
                fixtures_sha256=plan_mod.sha256_file(ROOT / 'eval/public/medium_dev.json'),
                private_manifest_sha256=plan_mod.sha256_file(ROOT / 'eval/medium_dev.json'),
                template_sha256=plan_mod.sha256_file(ROOT / 'prompts/reins-verify.md'),
                candidate_sha256=None,
                scope_policy_sha256=ws.scope_policy_sha256(),
                eval_dir=ROOT / 'eval',
                grade_mode='external_local',
                candidate='codex',
            )
            plan_path = root / 'plan.json'
            plan_path.write_text(json.dumps(plan_obj) + '\n', encoding='utf-8')
            metrics_in = root / 'submitted.jsonl'
            metrics_in.write_text(
                '\n'.join(json.dumps(x) for x in [plan_obj, row_ref, row_mut]) + '\n',
                encoding='utf-8',
            )
            metrics_out = root / 'graded.jsonl'
            rc = local_grade.main([
                '--private-manifest', str(ROOT / 'eval/medium_dev.json'),
                '--submissions', str(subs),
                '--metrics', str(metrics_in),
                '--output', str(metrics_out),
                '--plan', str(plan_path),
            ])
            self.assertEqual(rc, 0)
            out_rows = [json.loads(ln) for ln in metrics_out.read_text(encoding='utf-8').splitlines()[1:]]
            self.assertEqual(out_rows[0]['status'], 'pass')
            self.assertEqual(out_rows[0]['strict_status'], 'pass')
            self.assertEqual(out_rows[1]['status'], 'grade_failed')
            self.assertEqual(out_rows[1]['strict_status'], 'fail')

    def test_public_resume_after_edit_submits_without_keyerror_and_grades_privately(self):
        """#4/#12: Public resume-after-edit completes 2 turns cleanly, submits tar, and grades via local_grade."""
        pub_task = {
            'id': 'synth-rae-1',
            'split': 'dev',
            'prompt': 'Two-turn task',
            'editable': ['app.py'],
            'files': {
                'app.py': 'def val():\n    return 0\n',
            },
            'visible': 'import app\nassert app.val() == 2\n',
            'turns': ['Turn 1: prepare.', 'Turn 2: set val() to 2.'],
            'compact_after_turn': 0,
            'allowed_changes_this_turn': [[], ['app.py']],
        }
        priv_task = {
            **pub_task,
            'functional_grade': 'import app\nassert app.val() == 2\n',
            'constraint_grade': 'import app\nassert app.val() > 1\n',
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scratch = root / 'scratch'
            scratch.mkdir()
            subs = root / 'subs'
            subs.mkdir()
            agent = root / 'agent'
            agent.mkdir()

            turn_idx = {'n': 0}

            def _fake_capture(argv, cwd, env, seconds, **_kw):
                turn_idx['n'] += 1
                if turn_idx['n'] == 2:
                    (Path(cwd) / 'app.py').write_text('def val():\n    return 2\n', encoding='utf-8')
                raw = _pi_ok_bytes('s-rae')
                return telemetry.CommandResult(
                    outcome='exited', exit_code=0, raw_lines=raw.splitlines(),
                    line_timestamps=[0.1, 0.2, 0.3], captured_bytes=len(raw),
                    started_at=0.0, ended_at=0.3,
                )

            task_fix = stateful_trial.task_fixture(pub_task)
            with patch.object(run_mod, 'command_capture', side_effect=_fake_capture):
                row = stateful_trial.run_stateful_trial(
                    'pi', agent, 'openai-codex/gpt-6.2-sol', 'medium', 60,
                    task_fix, 'stock', 1, scratch, os.environ.copy(), run_mod,
                    track='resume-after-edit', force_compact=False, slot_index=0, submission_dir=subs,
                )
            self.assertEqual(row['status'], 'submitted')
            self.assertEqual(row['execution_status'], 'completed')
            self.assertEqual(row['metrics']['turns_completed'], 2)

            # Inline call without functional_grade must NOT swallow KeyError as invalid_jsonl -> grader_invalid
            turn_idx['n'] = 0
            with patch.object(run_mod, 'command_capture', side_effect=_fake_capture):
                row_inline = stateful_trial.run_stateful_trial(
                    'pi', agent, 'openai-codex/gpt-6.2-sol', 'medium', 60,
                    task_fix, 'stock', 1, scratch, os.environ.copy(), run_mod,
                    track='resume-after-edit', force_compact=False, slot_index=0, submission_dir=None,
                )
            self.assertEqual(row_inline['status'], 'grader_invalid')
            self.assertNotEqual(row_inline['status'], 'invalid_jsonl')

            # Unauthenticated local_grade grades submitted tar against private manifest -> pass!
            res = local_grade.grade_local_submission(
                priv_task, subs / row['submission'], suite='resume-after-edit', phase_status=row.get('phase_status'),
            )
            self.assertEqual(res['status'], 'pass')
            self.assertEqual(res['strict_status'], 'pass')

    def test_two_resumes_zero_duplicate_model_calls_and_ledger_shard_corrupt_tar_guards(self):
        """#6/#11/#13/#26/#29: Two real --resume passes with 0 duplicate calls + strict ledger/shard/corrupt-tar checks."""
        synth_manifest = [
            {
                'id': 'resume-t1', 'split': 'dev', 'prompt': 'Set x=1.',
                'editable': ['a.py'],
                'files': {'a.py': 'x = 0\n'},
                'visible': 'import a\nassert a.x == 1\n',
                'grade': 'import a\nassert a.x == 1\n',
            },
            {
                'id': 'resume-t2', 'split': 'dev', 'prompt': 'Set y=2.',
                'editable': ['b.py'],
                'files': {'b.py': 'y = 0\n'},
                'visible': 'import b\nassert b.y == 2\n',
                'grade': 'import b\nassert b.y == 2\n',
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = root / 'dev.json'
            manifest_path.write_text(json.dumps(synth_manifest), encoding='utf-8')
            agent = root / 'agent'
            agent.mkdir()
            (agent / 'auth.json').write_text('{}', encoding='utf-8')
            call_log = root / 'calls.log'
            fake_pi = root / 'fake-pi'
            _write_fake_pi_for_files(fake_pi, [{'a.py': 'x = 1\n', 'b.py': 'y = 2\n'}], call_log)

            # 1. Generate plan (2 tasks * 1 repeat * 1 arm = 2 slots)
            plan_path = root / 'plan.json'
            subprocess.run([
                sys.executable, str(ROOT / 'eval/run.py'),
                '--model', 'openai-codex/gpt-6.2-sol', '--thinking', 'medium',
                '--suite', 'smoke', '--manifest', str(manifest_path), '--split', 'dev',
                '--repeats', '1', '--stock-only', '--seconds', '30',
                '--plan-only', '--plan-out', str(plan_path),
            ], check=True)
            plan_obj = plan_mod.load_plan(plan_path)
            adm_path = root / 'adm.json'
            adm_path.write_text(json.dumps({
                'type': 'admission_receipt', 'admission_schema': 1, 'admitted': True,
                'holdout_touched': False, 'live_model_calls': 0,
                'plan_hash': plan_obj['plan_hash'],
                'runner_bundle_sha256': plan_obj['runner_bundle_sha256'],
                'grader_bundle_sha256': plan_obj['grader_sha256'],
                'gates': {g: {'passed': True, 'details': {'ok': True}} for g in run_mod.REQUIRED_ADMISSION_GATES},
            }), encoding='utf-8')

            # 2. Run slot 0 only (simulate interrupt after slot 0 + ledger written)
            out1 = root / 'run1.jsonl'
            att1 = root / 'run1.jsonl.attempts.jsonl'
            subprocess.run([
                sys.executable, str(ROOT / 'eval/run.py'),
                '--plan', str(plan_path), '--manifest', str(manifest_path),
                '--admission', str(adm_path), '--agent-dir', str(agent), '--pi', str(fake_pi),
                '--slot-index', '0', '--output', str(out1), '--confirm-isolated-and-authorized',
            ], check=True)
            self.assertEqual(len(call_log.read_text().splitlines()), 1)

            # 3. First --resume (slot 0 preserved, slot 1 executed -> total calls = 2)
            # Strip executed_slots from run1 header? No, resume full plan from a full-plan interrupted file:
            lines1 = out1.read_text(encoding='utf-8').splitlines()
            hdr_full = dict(plan_obj)
            interrupted1 = root / 'interrupted1.jsonl'
            interrupted1.write_text(json.dumps(hdr_full) + '\n' + lines1[1] + '\n', encoding='utf-8')

            out2 = root / 'run2.jsonl'
            subprocess.run([
                sys.executable, str(ROOT / 'eval/run.py'),
                '--plan', str(plan_path), '--manifest', str(manifest_path),
                '--admission', str(adm_path), '--agent-dir', str(agent), '--pi', str(fake_pi),
                '--resume', str(interrupted1), '--resume-attempts', str(att1),
                '--output', str(out2), '--confirm-isolated-and-authorized',
            ], check=True)
            self.assertEqual(len(call_log.read_text().splitlines()), 2)

            # 4. Second --resume on already-complete out2 -> 0 additional model calls!
            out3 = root / 'run3.jsonl'
            subprocess.run([
                sys.executable, str(ROOT / 'eval/run.py'),
                '--plan', str(plan_path), '--manifest', str(manifest_path),
                '--admission', str(adm_path), '--agent-dir', str(agent), '--pi', str(fake_pi),
                '--resume', str(out2), '--resume-attempts', str(out2.with_suffix('.jsonl.attempts.jsonl')),
                '--output', str(out3), '--confirm-isolated-and-authorized',
            ], check=True)
            self.assertEqual(len(call_log.read_text().splitlines()), 2)

            # 5. merge_runs without attempts_paths must NOT claim complete=True
            shards_dir = root / 'shards'
            shards_dir.mkdir()
            (shards_dir / 'part.jsonl').write_text(out2.read_text(encoding='utf-8'), encoding='utf-8')
            # Place an .attempts.jsonl in the SAME directory -> --parts <dir> must ignore it (#29)
            (shards_dir / 'part.jsonl.attempts.jsonl').write_text(
                att1.read_text(encoding='utf-8') + out2.with_suffix('.jsonl.attempts.jsonl').read_text(encoding='utf-8'),
                encoding='utf-8',
            )
            with self.assertRaises(ValueError):
                merge_runs.merge_runs(plan_obj, [shards_dir], root / 'm_no_att.jsonl', allow_incomplete=False)
            partial_res = merge_runs.merge_runs(plan_obj, [shards_dir], root / 'm_partial.jsonl', allow_incomplete=True)
            self.assertFalse(partial_res['complete'])
            self.assertFalse(partial_res['ledger_complete'])

            # 6. report.report rejects executed_slots mismatch and refuses complete without ledger (#6/#11/#26)
            recs = [json.loads(ln) for ln in out2.read_text(encoding='utf-8').splitlines()]
            bad_shard_hdr = dict(recs[0], executed_slots=[0])
            with self.assertRaises(ValueError):
                report_mod.report([bad_shard_hdr, *recs[1:]])
            # Empty attempts on v3 paired codex header cannot be head_to_head_comparison_complete
            paired_plan = plan_mod.build_plan(
                pi_version=run_mod.VERSION, codex_version='codex-cli 0.174.0',
                model='openai-codex/gpt-6.2-sol', thinking='medium',
                suite='smoke', split='dev', repeats=1, seconds_per_invocation=30,
                trial_seconds=None, retry_rate_limit=0, rate_limit_wait=60,
                arms=['stock', 'codex'], force_compact=None, tasks=[synth_manifest[0]],
                fixtures_sha256='a' * 64, template_sha256='b' * 64, candidate_sha256=None,
                scope_policy_sha256='c' * 64, eval_dir=ROOT / 'eval', candidate='codex',
            )
            paired_rows = [
                {'slot_index': s['slot_index'], 'task': s['task'], 'arm': s['arm'], 'repetition': s['repetition'],
                 'status': 'pass', 'functional_status': 'pass', 'pi_seconds': 1.0, 'metrics': {}}
                for s in paired_plan['schedule']
            ]
            rep_no_att = report_mod.report([paired_plan, *paired_rows], attempts=[])
            self.assertEqual(rep_no_att['decision'], 'incomplete_or_interrupted')

            # Default report() rejects legacy header (#26)
            legacy_hdr = {'type': 'experiment', 'suite': 'smoke', 'split': 'dev', 'model': 'm', 'repeats': 1, 'planned_runs': 1, 'arms': ['stock']}
            with self.assertRaises(ValueError):
                report_mod.report([legacy_hdr])

            # 7. Corrupt tar aborts resume BEFORE model call by default for all 3 statuses (#13)
            subs = root / 'subs'
            subs.mkdir()
            s0 = paired_plan['schedule'][0]
            bad_tar = subs / f"{s0['task']}-{s0['repetition']}-{s0['arm']}.tar"
            bad_tar.write_bytes(b'corrupted')
            scheduled = [(synth_manifest[0], s['arm'], s['repetition']) for s in paired_plan['schedule']]
            for st in ('submitted', 'grader_invalid', 'grader_timeout'):
                bad_run = root / f'bad_{st}.jsonl'
                bad_run.write_text(json.dumps(paired_plan) + '\n' + json.dumps({
                    'slot_index': 0, 'task': s0['task'], 'arm': s0['arm'], 'repetition': s0['repetition'],
                    'status': st, 'submission': bad_tar.name, 'submission_sha256': '0' * 64,
                }) + '\n', encoding='utf-8')
                with self.assertRaises(ValueError):
                    run_mod.load_resumable_state(bad_run, paired_plan, scheduled, submission_dir=subs)
                self.assertTrue(bad_tar.exists())

    def test_same_file_export_preserves_unique_tar_and_rejects_receipt_collision(self):
        """#14: src_tar == dest_tar + remove_source=True must NEVER unlink the unique copy."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            tar_path = d / 'task-a-1-stock.tar'
            tar_path.write_bytes(b'unique-tar-bytes')
            sha = plan_mod.sha256_file(tar_path)
            receipt_path = d / 'receipt.json'

            # Colliding receipt_path must be rejected immediately
            with self.assertRaises(ValueError):
                export_submission.export_local_submission(
                    tar_path, d, expected_sha256=sha, task='task-a', repetition=1, arm='stock',
                    plan_hash='a' * 64, slot_index=0, receipt_path=tar_path, remove_source=True,
                )

            # Same-path export with remove_source=True must preserve the unique tar!
            receipt = export_submission.export_local_submission(
                tar_path, d, expected_sha256=sha, task='task-a', repetition=1, arm='stock',
                plan_hash='a' * 64, slot_index=0, receipt_path=receipt_path, remove_source=True,
            )
            self.assertFalse(receipt['source_cleaned'])
            self.assertTrue(tar_path.is_file())
            self.assertEqual(plan_mod.sha256_file(tar_path), sha)
            self.assertTrue(receipt_path.is_file())

    def test_unexpected_xfail_is_grader_invalid_and_batch_regrades_public_invalid_with_scope(self):
        """#9/#10/#23: Unexpected pytest.xfail -> grader_invalid; batch regrades public-only invalid & copies scope_status."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. pytest xfail report -> grader_invalid (uses real pytest if installed, else emits exact pytest_results JSON)
            work = root / 'xfail_work'
            work.mkdir()
            (work / 'test_z.py').write_text('import pytest\ndef test_z():\n    pytest.xfail("not allowed")\n', encoding='utf-8')
            has_pytest = subprocess.run([sys.executable, '-c', 'import pytest'], check=False, capture_output=True).returncode == 0
            if has_pytest:
                st, fail, rep = external_grade._run_pytest_group(
                    work, ['test_z.py::test_z'], 'partial_fix', os.environ.copy(),
                )
            else:
                def _fake_pytest_cmd(cmd, cwd, run_env, secs, merge_stderr=False):
                    rpath = Path(run_env['REINS_PYTEST_REPORT_JSON'])
                    rpath.write_text(json.dumps({
                        'collected': 1, 'executed': 1, 'passed': 0, 'failed': 0, 'errors': 0,
                        'skipped': 0, 'xfailed': 1, 'xpassed': 0, 'exit_code': 0,
                        'collected_nodeids': ['test_z.py::test_z'],
                        'executed_nodeids': ['test_z.py::test_z'],
                        'node_outcomes': {'test_z.py::test_z': 'xfail'},
                    }), encoding='utf-8')
                    return ('exited', 0, b'1 xfailed\n')
                with patch.object(external_grade.run, 'command', side_effect=_fake_pytest_cmd):
                    st, fail, rep = external_grade._run_pytest_group(
                        work, ['test_z.py::test_z'], 'partial_fix', os.environ.copy(),
                    )
            self.assertEqual(st, 'grader_invalid')
            self.assertEqual(fail, 'unexpected_xfail_or_xpass')
            self.assertEqual(rep['node_outcomes'].get('test_z.py::test_z'), 'xfail')

            # 2. grade_external_batch re-grades status=pass + public_contract_status=grader_invalid & forwards scope_status
            arch_dir = root / 'archives'
            arch_dir.mkdir()
            arch_file = arch_dir / 't1.tar'
            arch_file.write_bytes(b'arch')
            subs_dir = root / 'subs'
            subs_dir.mkdir()
            sub_file = subs_dir / 't1-1-stock.tar'
            sub_file.write_bytes(b'sub')
            priv_dir = root / 'private'
            priv_dir.mkdir()
            (priv_dir / 't1.json').write_text(json.dumps({'id': 't1', 'test_patch': '', 'fail_to_pass': ['test_a'], 'pass_to_pass': []}), encoding='utf-8')
            manifest = [{'id': 't1', 'split': 'dev', 'prompt': 'Fix', 'archive': 't1.tar', 'archive_sha256': plan_mod.sha256_file(arch_file), 'source_commit': 'a' * 40}]
            manifest_path = root / 'swebench.json'
            manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
            hdr = {
                'type': 'experiment', 'suite': 'swebench', 'grade_mode': 'separate',
                'fixtures_sha256': plan_mod.sha256_file(manifest_path),
                'repeats': 1, 'arms': ['stock'],
            }
            row_in = {
                'task': 't1', 'arm': 'stock', 'repetition': 1,
                'status': 'pass', 'upstream_status': 'pass',
                'public_contract_status': 'grader_invalid',
                'submission': 't1-1-stock.tar', 'submission_sha256': plan_mod.sha256_file(sub_file),
            }
            metrics_in = root / 'in.jsonl'
            metrics_in.write_text(json.dumps(hdr) + '\n' + json.dumps(row_in) + '\n', encoding='utf-8')
            metrics_out = root / 'out.jsonl'

            fake_graded = {
                **row_in,
                'status': 'pass', 'failure_category': None,
                'public_contract_status': 'pass', 'scope_status': 'pass', 'strict_status': 'pass',
            }
            fake_stdout = (json.dumps(hdr) + '\n' + json.dumps(fake_graded) + '\n').encode('utf-8')
            with patch.object(grade_external_batch.subprocess, 'run') as mock_run:
                mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout=fake_stdout)
                with patch.object(sys, 'argv', [
                    'grade_external_batch.py', '--manifest', str(manifest_path),
                    '--archives', str(arch_dir), '--private', str(priv_dir),
                    '--submissions', str(subs_dir), '--metrics', str(metrics_in),
                    '--output', str(metrics_out),
                ]):
                    grade_external_batch.main()
                self.assertEqual(mock_run.call_count, 1)
            out_row = json.loads(metrics_out.read_text(encoding='utf-8').splitlines()[1])
            self.assertEqual(out_row['public_contract_status'], 'pass')
            self.assertEqual(out_row['scope_status'], 'pass')

    def test_crash_after_ledger_fsync_recovers_pre_and_post_export_with_zero_duplicate_calls(self):
        """#11/#13 (Review 4 #1): os._exit(77) right after AttemptLedger.record fsync recovers in pre/post-export resume with 0 duplicate calls."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = root / 'agent'
            agent.mkdir()
            (agent / 'auth.json').write_text('{}', encoding='utf-8')
            call_log = root / 'calls.log'
            fake_pi = root / 'fake-pi'
            _write_fake_pi_for_files(fake_pi, [{}], call_log)

            plan_path = root / 'plan.json'
            subprocess.run([
                sys.executable, str(ROOT / 'eval/run.py'),
                '--model', 'openai-codex/gpt-6.2-sol', '--thinking', 'medium',
                '--suite', 'medium-dev', '--split', 'dev', '--repeats', '1',
                '--stock-only', '--seconds', '30', '--plan-only', '--plan-out', str(plan_path),
            ], check=True)
            plan_obj = plan_mod.load_plan(plan_path)
            adm_path = root / 'adm.json'
            adm_path.write_text(json.dumps({
                'type': 'admission_receipt', 'admission_schema': 1, 'admitted': True,
                'holdout_touched': False, 'live_model_calls': 0,
                'plan_hash': plan_obj['plan_hash'],
                'runner_bundle_sha256': plan_obj['runner_bundle_sha256'],
                'grader_bundle_sha256': plan_obj['grader_sha256'],
                'gates': {g: {'passed': True, 'details': {'ok': True}} for g in run_mod.REQUIRED_ADMISSION_GATES},
            }), encoding='utf-8')

            orig_subs = root / 'orig_subs'
            orig_subs.mkdir()
            crashed_out = root / 'crashed.jsonl'
            crashed_att = root / 'crashed.jsonl.attempts.jsonl'

            crash_wrapper = f"""
import os
import sys
sys.path.insert(0, {str(ROOT / 'eval')!r})
import telemetry
import run

record = telemetry.AttemptLedger.record

def crash_after_fsync(self, *args, **kwargs):
    record(self, *args, **kwargs)
    os._exit(77)

telemetry.AttemptLedger.record = crash_after_fsync
run.main()
"""
            run_args = [
                '--plan', str(plan_path), '--admission', str(adm_path),
                '--agent-dir', str(agent), '--pi', str(fake_pi), '--slot-index', '0',
                '--confirm-isolated-and-authorized',
            ]
            cp = subprocess.run([
                sys.executable, '-c', crash_wrapper, *run_args,
                '--submission-dir', str(orig_subs), '--output', str(crashed_out),
            ], check=False)
            self.assertEqual(cp.returncode, 77)
            self.assertEqual(len(crashed_out.read_text(encoding='utf-8').splitlines()), 1)
            self.assertEqual(len(crashed_att.read_text(encoding='utf-8').splitlines()), 1)
            self.assertEqual(len(call_log.read_text(encoding='utf-8').splitlines()), 1)

            prior_attempt = json.loads(crashed_att.read_text(encoding='utf-8'))
            snapshot = prior_attempt['result_row']
            self.assertEqual(snapshot['status'], 'submitted')
            sub_name = snapshot['submission']
            sub_sha = snapshot['submission_sha256']
            self.assertEqual(prior_attempt['submission'], sub_name)
            self.assertEqual(prior_attempt['submission_sha256'], sub_sha)

            def resume(directory, output, ledger=crashed_att):
                args = [
                    sys.executable, str(ROOT / 'eval/run.py'), *run_args,
                    '--submission-dir', str(directory), '--resume', str(crashed_out),
                    '--output', str(root / output),
                ]
                if ledger is not None:
                    args.extend(['--resume-attempts', str(ledger)])
                return subprocess.run(args, capture_output=True, text=True)

            expected = {**snapshot, **telemetry.summarize_attempts([prior_attempt])}
            resumed = resume(orig_subs, 'pre-export.jsonl')
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            self.assertEqual(len(call_log.read_text(encoding='utf-8').splitlines()), 1)
            pre_rows = (root / 'pre-export.jsonl').read_text(encoding='utf-8').splitlines()[1:]
            self.assertEqual([json.loads(line) for line in pre_rows], [expected])

            host_subs = root / 'host_subs'
            host_subs.mkdir()
            export_submission.export_local_submission(
                orig_subs / sub_name, host_subs,
                expected_sha256=sub_sha, task=snapshot['task'],
                repetition=snapshot['repetition'], arm=snapshot['arm'],
                plan_hash=plan_obj['plan_hash'], slot_index=0,
                receipt_path=root / 'export_receipt.json', remove_source=True,
            )
            self.assertFalse((orig_subs / sub_name).exists())
            resumed = resume(host_subs, 'post-export.jsonl')
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            self.assertEqual(len(call_log.read_text(encoding='utf-8').splitlines()), 1)
            post_rows = (root / 'post-export.jsonl').read_text(encoding='utf-8').splitlines()[1:]
            self.assertEqual([json.loads(line) for line in post_rows], [expected])

            unowned = resume(host_subs, 'unowned.jsonl', ledger=None)
            self.assertEqual(unowned.returncode, 2, unowned.stderr)
            self.assertIn('unowned existing submission tar', unowned.stderr)

            legacy_attempt = dict(prior_attempt)
            del legacy_attempt['result_row']
            legacy_ledger = root / 'legacy.attempts.jsonl'
            legacy_ledger.write_text(json.dumps(legacy_attempt) + '\n', encoding='utf-8')
            unrecoverable = resume(host_subs, 'unrecoverable.jsonl', ledger=legacy_ledger)
            self.assertEqual(unrecoverable.returncode, 2, unrecoverable.stderr)
            self.assertIn('missing result_row', unrecoverable.stderr)

            missing = resume(orig_subs, 'missing.jsonl')
            self.assertEqual(missing.returncode, 2, missing.stderr)
            self.assertIn('submission file missing', missing.stderr)

            with (host_subs / sub_name).open('ab') as tar:
                tar.write(b'broken')
            corrupt = resume(host_subs, 'corrupt.jsonl')
            self.assertEqual(corrupt.returncode, 2, corrupt.stderr)
            self.assertIn('submission SHA-256 mismatch', corrupt.stderr)
            self.assertFalse((root / 'corrupt.jsonl').exists())
            self.assertFalse((root / 'corrupt.jsonl.attempts.jsonl').exists())
            self.assertEqual(len(call_log.read_text(encoding='utf-8').splitlines()), 1)

    def test_rate_limited_ledger_with_pass_row_rejected_by_merge_and_report(self):
        """#6/#11 (Review 4 #2): rate_limited attempt in ledger with status=pass final row must be rejected."""
        synth_tasks = [{'id': 'swe-1', 'prompt': 'Fix', 'editable': ['a.py'], 'files': {'a.py': 'x=1\n'}}]
        plan_obj = plan_mod.build_plan(
            pi_version=run_mod.VERSION, codex_version='codex-cli 0.174.0',
            model='openai-codex/gpt-6.2-sol', thinking='medium',
            suite='swebench', split='dev', repeats=1, seconds_per_invocation=60,
            trial_seconds=None, retry_rate_limit=0, rate_limit_wait=60,
            arms=['stock', 'codex'], force_compact=None, tasks=synth_tasks,
            fixtures_sha256='a' * 64, template_sha256='b' * 64, candidate_sha256=None,
            scope_policy_sha256='c' * 64, eval_dir=ROOT / 'eval', grade_mode='separate', candidate='codex',
        )
        rows = [
            {
                'slot_index': s['slot_index'], 'task': s['task'], 'arm': s['arm'], 'repetition': s['repetition'],
                'status': 'pass', 'public_contract_status': 'pass', 'upstream_status': 'pass',
                'strict_status': 'pass', 'pi_seconds': 5.0, 'attempt_count': 1, 'selected_attempt': 1,
                'metrics': {'assistant_reported_tokens': {'input': 10, 'output': 5, 'cacheRead': 0, 'cacheWrite': 0, 'totalTokens': 15}},
            }
            for s in plan_obj['schedule']
        ]
        bad_attempts = [
            {
                'type': 'attempt', 'plan_hash': plan_obj['plan_hash'],
                'slot_index': s['slot_index'], 'task': s['task'], 'arm': s['arm'], 'repetition': s['repetition'],
                'attempt': 1, 'status': 'rate_limited',
            }
            for s in plan_obj['schedule']
        ]
        good_attempts = [dict(a, status='submitted') for a in bad_attempts]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shard = root / 'shard.jsonl'
            shard.write_text('\n'.join(json.dumps(x) for x in [plan_obj, *rows]) + '\n', encoding='utf-8')
            bad_att_path = root / 'bad.attempts.jsonl'
            bad_att_path.write_text('\n'.join(json.dumps(x) for x in bad_attempts) + '\n', encoding='utf-8')
            good_att_path = root / 'good.attempts.jsonl'
            good_att_path.write_text('\n'.join(json.dumps(x) for x in good_attempts) + '\n', encoding='utf-8')

            with self.assertRaisesRegex(ValueError, "status='rate_limited'.*status='pass'"):
                merge_runs.merge_runs(plan_obj, [shard], root / 'm_bad.jsonl', attempts_paths=[bad_att_path])
            with self.assertRaisesRegex(ValueError, "status='rate_limited'.*status='pass'"):
                report_mod.report([plan_obj, *rows], attempts=bad_attempts)

            # Valid submitted -> pass transition succeeds in both merge_runs and report
            ok_merge = merge_runs.merge_runs(plan_obj, [shard], root / 'm_ok.jsonl', attempts_paths=[good_att_path])
            self.assertTrue(ok_merge['complete'])
            ok_rep = report_mod.report([plan_obj, *rows], attempts=good_attempts)
            self.assertEqual(ok_rep['decision'], 'head_to_head_comparison_complete')

    @unittest.skipUnless(os.environ.get('REINS_TEST_DOCKER') == '1', 'set REINS_TEST_DOCKER=1 with pi-reins-grader:v3 available')
    def test_real_external_grade_regrades_public_contract_grader_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            archives = root / 'archives'
            submissions = root / 'submissions'
            private = root / 'private'
            source = root / 'source'
            for directory in (archives, submissions, private, source):
                directory.mkdir()
            (source / 'test_example.py').write_text(
                'def test_existing():\n    assert True\n\n'
                'def test_fix():\n    assert True\n', encoding='utf-8',
            )
            archive_sha = external_trial.pack(source, archives / 't1.tar')
            submission_sha = external_trial.pack(source, submissions / 't1-1-stock.tar')

            tasks = [{
                'id': 't1', 'split': 'dev', 'prompt': 'Fix', 'archive': 't1.tar',
                'archive_sha256': archive_sha, 'source_commit': 'a' * 40,
            }]
            manifest = root / 'swebench.json'
            manifest.write_text(json.dumps(tasks), encoding='utf-8')
            (private / 't1.json').write_text(json.dumps({
                'id': 't1', 'archive_sha256': archive_sha, 'test_patch': '', 'gold_files': [],
                'fail_to_pass': ['test_example.py::test_fix'],
                'pass_to_pass': ['test_example.py::test_existing'],
                'public_contract_patch': (
                    'diff --git a/test_public.py b/test_public.py\n'
                    'new file mode 100644\n--- /dev/null\n+++ b/test_public.py\n'
                    '@@ -0,0 +1,2 @@\n+def test_contract():\n+    assert True\n'
                ),
                'public_contract_tests': ['test_public.py::test_contract'],
            }), encoding='utf-8')
            header = plan_mod.build_plan(
                pi_version=run_mod.VERSION, codex_version=None,
                model='openai-codex/gpt-6.2-sol', thinking='medium',
                suite='swebench', split='dev', repeats=1, seconds_per_invocation=30,
                trial_seconds=None, retry_rate_limit=0, rate_limit_wait=60, arms=['stock'],
                force_compact=None, tasks=tasks, fixtures_sha256=plan_mod.sha256_file(manifest),
                template_sha256='b' * 64, candidate_sha256=None, scope_policy_sha256='c' * 64,
                eval_dir=ROOT / 'eval', grade_mode='separate', stock_only=True,
            )
            row = {
                **header['schedule'][0],
                'status': 'pass', 'upstream_status': 'pass',
                'public_contract_status': 'grader_invalid',
                'public_contract_failure_category': 'prior_stale_error',
                'submission': 't1-1-stock.tar', 'submission_sha256': submission_sha,
            }
            metrics = root / 'submitted.jsonl'
            metrics.write_text(json.dumps(header) + '\n' + json.dumps(row) + '\n', encoding='utf-8')
            output = root / 'graded.jsonl'
            subprocess.run([
                sys.executable, str(ROOT / 'eval/grade_external_batch.py'),
                '--manifest', str(manifest), '--archives', str(archives), '--private', str(private),
                '--submissions', str(submissions), '--metrics', str(metrics), '--output', str(output),
                '--image', 'pi-reins-grader:v3',
            ], check=True)
            _, graded = map(json.loads, output.read_text(encoding='utf-8').splitlines())
            self.assertEqual(graded['status'], 'pass', graded)
            self.assertEqual(graded['upstream_status'], 'pass')
            self.assertEqual(graded['public_contract_status'], 'pass')
            self.assertIsNone(graded['public_contract_failure_category'])
            self.assertEqual(graded['scope_status'], 'pass')
            self.assertEqual(graded['strict_status'], 'pass')
            self.assertEqual(graded['submission_sha256'], submission_sha)


if __name__ == '__main__':
    unittest.main()
