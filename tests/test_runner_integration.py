#!/usr/bin/env python3
"""Docker hygiene and full end-to-end offline integration tests (#4, #7, #14, #28, #29)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import unittest
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import export_submission
import external_trial
import merge_runs
import plan as plan_mod
import report as rep
import run as run_mod


def _write_exec(path: Path, content: str) -> Path:
    path.write_text(content, encoding='utf-8')
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _make_valid_admission_receipt(path: Path, *, plan_obj: dict) -> Path:
    """Create a schema-valid v3 admission receipt bound to plan_obj for offline stub integration tests."""
    gates = {g: {'passed': True, 'details': {'skipped': False}} for g in run_mod.REQUIRED_ADMISSION_GATES}
    receipt = {
        'type': 'admission_receipt',
        'admission_schema': 1,
        'admitted': True,
        'plan_hash': plan_obj['plan_hash'],
        'holdout_touched': False,
        'live_model_calls': 0,
        'runner_bundle_sha256': plan_obj['runner_bundle_sha256'],
        'grader_bundle_sha256': plan_obj['grader_sha256'],
        'gates': gates,
    }
    path.write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    return path


class RunnerIntegrationTests(unittest.TestCase):
    def test_resume_without_ledger_preserves_wrong_submission(self):
        cases = {
            'renamed': 'def renamed(value): return int(float(value) * 100)',
            'missing_flush': (
                'import sys\n'
                'class Stream:\n    def write(self, text): pass\n'
                'def cents(value):\n    sys.stdout = Stream()\n    return int(value) * 100'
            ),
        }
        for case, source in cases.items():
            with self.subTest(case=case):
                self.assert_resume_preserves_failure(source)

    def assert_resume_preserves_failure(self, source):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = root / 'agent'
            agent.mkdir()
            (agent / 'auth.json').write_text('{"oauth": true}', encoding='utf-8')
            manifest = root / 'dev.json'
            manifest.write_text(json.dumps([{
                'id': 'rounding', 'split': 'dev', 'prompt': 'Fix cents',
                'source': 'def cents(value):\n    return 0',
                'visible': 'assert cents("1.00") == 100',
                'grade': 'assert cents("1.50") == 150',
            }]), encoding='utf-8')
            counter = root / 'calls.txt'
            fake = _write_exec(root / 'fake-pi', f'''#!{sys.executable}
import json, pathlib, sys
args = sys.argv[1:]
if '--version' in args:
    print('1.9.1')
    sys.exit(0)
if args[:2] == ['auth', 'check']:
    print(json.dumps({{'authType': 'oauth', 'status': 'ready'}}))
    sys.exit(0)
if '--list-models' in args:
    print('openai-codex gpt-6.2-sol')
    sys.exit(0)
counter = pathlib.Path({str(counter)!r})
source = 'def cents(value): return int(float(value) * 100)' if counter.exists() else {source!r}
with counter.open('a') as out:
    out.write('called' + chr(10))
pathlib.Path('solution.py').write_text(source)
for event in (
    {{'type': 'session'}},
    {{'type': 'message_end', 'message': {{'role': 'assistant', 'stopReason': 'stop',
        'usage': {{'input': 1, 'output': 1, 'cacheRead': 0, 'cacheWrite': 0, 'totalTokens': 2}}}}}},
    {{'type': 'agent_settled', 'aborted': False}},
):
    print(json.dumps(event))
''')
            cmd = [sys.executable, '-B', str(ROOT / 'eval/run.py'), '--manifest', str(manifest)]
            plan = root / 'plan.json'
            planned = subprocess.run([*cmd, '--model', 'openai-codex/gpt-6.2-sol', '--thinking', 'medium',
                                      '--suite', 'smoke', '--stock-only', '--repeats', '1', '--seconds', '30',
                                      '--plan-only', '--plan-out', str(plan)], capture_output=True, text=True)
            self.assertEqual(planned.returncode, 0, planned.stderr)
            receipt = _make_valid_admission_receipt(root / 'admission.json', plan_obj=plan_mod.load_plan(plan))
            cmd += ['--pi', str(fake), '--agent-dir', str(agent), '--plan', str(plan),
                    '--admission', str(receipt), '--confirm-isolated-and-authorized']
            first, resumed = root / 'first.jsonl', root / 'resumed.jsonl'
            result = subprocess.run([*cmd, '--output', str(first)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            result = subprocess.run([*cmd, '--output', str(resumed), '--resume', str(first)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertEqual(counter.read_text().splitlines(), ['called'])
            first_row, = [json.loads(line) for line in first.read_text().splitlines()[1:]]
            resumed_row, = [json.loads(line) for line in resumed.read_text().splitlines()[1:]]
            self.assertEqual(first_row['status'], 'grade_failed')
            self.assertEqual(resumed_row, first_row)

    def test_dockerfile_copy_paths_match_dockerignore_and_exclude_contracts(self):
        dockerfile = (ROOT / 'eval/docker/Dockerfile').read_text(encoding='utf-8')
        dockerignore = (ROOT / 'eval/docker/Dockerfile.dockerignore').read_text(encoding='utf-8')
        compose = (ROOT / 'eval/docker/compose.yml').read_text(encoding='utf-8')

        allowed = {
            line[1:].strip()
            for line in dockerignore.splitlines()
            if line.strip().startswith('!')
        }
        copied_sources = []
        for line in dockerfile.splitlines():
            stripped = line.strip()
            if stripped.startswith('COPY '):
                parts = stripped.split()[1:-1]
                copied_sources.extend(parts)

        self.assertTrue(copied_sources)
        for src in copied_sources:
            self.assertIn(src, allowed, f'Dockerfile COPY source {src!r} missing from Dockerfile.dockerignore')
            self.assertTrue((ROOT / src).is_file(), f'Dockerfile COPY source {src!r} does not exist on disk')

        self.assertNotIn('eval/swebench_contracts.py', copied_sources)
        self.assertNotIn('eval/swebench_contracts.py', allowed)
        self.assertNotIn('eval/external_grade.py', copied_sources)
        self.assertNotIn('eval/medium_dev.json', copied_sources)
        self.assertIn('eval/public/medium_dev.json', copied_sources)
        self.assertIn('target: runner', compose)
        self.assertIn('size=512m', compose)
        self.assertIn('profiles: [project]', compose)

    def test_counterexample_28_and_29_full_roundtrip_plan_restore_real_check_resume_merge_report(self):
        """End-to-end: --plan-only -> --plan restore -> real check.py execution -> 2x resume -> merge -> report v3."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / 'pi_agent'
            agent_dir.mkdir()
            (agent_dir / 'auth.json').write_text('{"oauth": true}\n', encoding='utf-8')
            codex_home = root / 'codex_home'
            codex_home.mkdir()
            call_log = root / 'stub_calls.txt'

            # Stub Pi 1.9.1 that ACTUALLY edits solution.py and runs `python3 -B check.py`!
            fake_pi = _write_exec(root / 'fake-pi', f'''#!{sys.executable}
import json, pathlib, subprocess, sys
args = sys.argv[1:]
if '--version' in args:
    print('1.9.1')
    sys.exit(0)
if args[:2] == ['auth', 'check']:
    print(json.dumps({{'authType': 'oauth', 'status': 'ready'}}))
    sys.exit(0)
if '--list-models' in args:
    print('openai-codex gpt-6.2-sol')
    sys.exit(0)
with open({str(call_log)!r}, 'a') as fh:
    fh.write('pi\\n')
sol = pathlib.Path('solution.py')
if sol.exists():
    txt = sol.read_text(encoding='utf-8')
    sol.write_text(txt.replace('return a - b', 'return a + b').replace('return a * b', 'return a + b'), encoding='utf-8')
chk = subprocess.run([sys.executable, '-B', 'check.py'], capture_output=True, text=True)
events = [
    {{'type': 'session', 'id': 'sess-1'}},
    {{'type': 'tool_execution_start', 'toolCallId': 'c1', 'toolName': 'bash', 'args': {{'command': 'python3 -B check.py'}}}},
    {{'type': 'tool_execution_end', 'toolCallId': 'c1', 'toolName': 'bash', 'isError': chk.returncode != 0,
      'result': {{'exitCode': chk.returncode, 'content': [{{'type': 'text', 'text': chk.stdout}}]}}}},
    {{'type': 'message_end', 'message': {{'role': 'assistant', 'stopReason': 'stop',
      'usage': {{'input': 1000, 'output': 200, 'cacheRead': 500, 'cacheWrite': 0, 'totalTokens': 1700}}}}}},
    {{'type': 'agent_settled', 'aborted': False}},
]
for e in events:
    print(json.dumps(e))
''')

            # Stub Codex 0.174.0 that ACTUALLY edits solution.py and runs `python3 -B check.py`!
            fake_codex = _write_exec(root / 'fake-codex', f'''#!{sys.executable}
import json, pathlib, subprocess, sys
args = sys.argv[1:]
if '--version' in args:
    print('codex-cli 0.174.0')
    sys.exit(0)
if args[:2] == ['login', 'status']:
    print('Logged in using ChatGPT')
    sys.exit(0)
with open({str(call_log)!r}, 'a') as fh:
    fh.write('codex\\n')
sol = pathlib.Path('solution.py')
if sol.exists():
    txt = sol.read_text(encoding='utf-8')
    sol.write_text(txt.replace('return a - b', 'return a + b').replace('return a * b', 'return a + b'), encoding='utf-8')
chk = subprocess.run([sys.executable, '-B', 'check.py'], capture_output=True, text=True)
events = [
    {{'type': 'thread.started', 'thread_id': 'th-1'}},
    {{'type': 'item.started', 'item': {{'id': 'i1', 'type': 'command_execution', 'command': 'python3 -B check.py'}}}},
    {{'type': 'item.completed', 'item': {{'id': 'i1', 'type': 'command_execution', 'command': 'python3 -B check.py',
      'exit_code': chk.returncode, 'status': 'completed' if chk.returncode == 0 else 'failed', 'aggregated_output': chk.stdout}}}},
    {{'type': 'turn.completed', 'usage': {{'input_tokens': 1500, 'cached_input_tokens': 500, 'output_tokens': 250}}}},
]
for e in events:
    print(json.dumps(e))
''')

            # 1. Create synthetic pure-Dev manifest (NEVER opens mixed tasks.json! #2)
            synth_manifest = root / 'synth_dev.json'
            synth_manifest.write_text(json.dumps([
                {
                    'id': 'synth-add',
                    'split': 'dev',
                    'source': 'def add(a, b):\n    return a - b\n',
                    'prompt': 'Fix add(a, b) in solution.py to return a + b.',
                    'visible': 'assert add(2, 3) == 5\n',
                    'grade': 'assert add(10, 20) == 30\n',
                },
            ]), encoding='utf-8')

            plan_path = root / 'plan.json'
            proc_plan = subprocess.run([
                sys.executable, str(ROOT / 'eval/run.py'),
                '--model', 'openai-codex/gpt-6.2-sol',
                '--thinking', 'medium',
                '--suite', 'smoke',
                '--manifest', str(synth_manifest),
                '--split', 'dev',
                '--repeats', '1',
                '--candidate', 'codex',
                '--seconds', '30',
                '--plan-only',
                '--plan-out', str(plan_path),
            ], capture_output=True, text=True, check=False)
            self.assertEqual(proc_plan.returncode, 0, proc_plan.stderr)
            plan_obj = plan_mod.load_plan(plan_path)
            total_slots = len(plan_obj['schedule'])
            receipt_path = _make_valid_admission_receipt(root / 'admission.json', plan_obj=plan_obj)

            # 2. Execute shard 0 using ONLY --plan (restoring model/thinking/suite/repeats/candidate! #29)
            parts_dir = root / 'parts'
            parts_dir.mkdir()
            part1 = parts_dir / 'part1.jsonl'
            att1 = root / 'att1.jsonl'
            r1 = subprocess.run([
                sys.executable, str(ROOT / 'eval/run.py'),
                '--pi', str(fake_pi), '--codex', str(fake_codex),
                '--agent-dir', str(agent_dir), '--codex-home', str(codex_home),
                '--manifest', str(synth_manifest),
                '--plan', str(plan_path), '--admission', str(receipt_path),
                '--slot-index', '0', '--output', str(part1), '--attempts-output', str(att1),
                '--confirm-isolated-and-authorized',
            ], capture_output=True, text=True, check=False)
            self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)

            # 3. Execute remaining slots via shard 2
            part2 = parts_dir / 'part2.jsonl'
            att2 = root / 'att2.jsonl'
            rest_spec = f'1-{total_slots - 1}' if total_slots > 2 else '1'
            r2 = subprocess.run([
                sys.executable, str(ROOT / 'eval/run.py'),
                '--pi', str(fake_pi), '--codex', str(fake_codex),
                '--agent-dir', str(agent_dir), '--codex-home', str(codex_home),
                '--manifest', str(synth_manifest),
                '--plan', str(plan_path), '--admission', str(receipt_path),
                '--slot-index', rest_spec, '--output', str(part2), '--attempts-output', str(att2),
                '--confirm-isolated-and-authorized',
            ], capture_output=True, text=True, check=False)
            self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)

            # 4. Merge shards via --parts directory expansion (#29)
            merged = root / 'merged.jsonl'
            merged_att = root / 'merged_attempts.jsonl'
            summary = merge_runs.merge_runs(
                plan_obj, [parts_dir], merged,
                attempts_paths=[att1, att2], attempts_output=merged_att,
            )
            self.assertTrue(summary['complete'])
            self.assertEqual(summary['merged_slots'], total_slots)

            # 5. Verify exact stub invocation count == total_slots and actual functional pass!
            calls = call_log.read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(calls), total_slots)

            records = [json.loads(line) for line in merged.read_text(encoding='utf-8').splitlines() if line.strip()]
            for data_row in records[1:]:
                self.assertEqual(data_row['functional_status'], 'pass')
                self.assertEqual(data_row['strict_status'], 'pass')
            att_records = [json.loads(line) for line in merged_att.read_text(encoding='utf-8').splitlines() if line.strip()]
            rep_data = rep.report(records, attempts=att_records, allow_legacy=False)
            self.assertEqual(rep_data['decision'], 'head_to_head_comparison_complete')
            self.assertFalse(rep_data['legacy_mode'])
            self.assertEqual(rep_data['arms']['stock']['functional_pass_rate'], 1.0)
            self.assertEqual(rep_data['arms']['codex']['functional_pass_rate'], 1.0)
            self.assertIsNotNone(rep_data['arms']['stock']['api_equivalent_cost_usd'])
            self.assertIsNotNone(rep_data['arms']['codex']['api_equivalent_cost_usd'])

    def test_counterexample_28_external_pack_export_merge_roundtrip(self):
        """End-to-end external tar path: pack -> export_submission (fsynced receipt + cleanup) -> merge_runs."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / 'work'
            work.mkdir()
            (work / 'mod.py').write_text('X = 42\n', encoding='utf-8')
            runner_subs = root / 'runner_subs'
            host_subs = root / 'host_subs'
            runner_subs.mkdir()

            tasks = [{'id': 'ext-demo', 'prompt': 'Fix mod', 'archive': 'ext-demo.tar',
                      'archive_sha256': 'c' * 64, 'source_commit': 'd' * 40}]
            plan_obj = plan_mod.build_plan(
                pi_version='1.9.1', codex_version='codex-cli 0.174.0',
                model='openai-codex/gpt-6.2-sol', thinking='medium',
                suite='swebench', split='dev', repeats=1,
                seconds_per_invocation=120, trial_seconds=None,
                retry_rate_limit=0, rate_limit_wait=60,
                arms=['stock', 'codex'], force_compact=None,
                tasks=tasks, fixtures_sha256='f' * 64, template_sha256='a' * 64,
                candidate_sha256=None, scope_policy_sha256='b' * 64,
                eval_dir=ROOT / 'eval', grade_mode='separate', stock_only=False, candidate='codex',
            )
            receipt_log = root / 'export_receipts.jsonl'
            shards = []
            for slot in plan_obj['schedule']:
                tar_name = plan_mod.expected_submission_filename(slot['task'], slot['repetition'], slot['arm'])
                src_tar = runner_subs / tar_name
                sha = external_trial.pack(work, src_tar, allow_git=False)
                rec = export_submission.export_local_submission(
                    src_tar, host_subs,
                    expected_sha256=sha, task=slot['task'], repetition=slot['repetition'], arm=slot['arm'],
                    plan_hash=plan_obj['plan_hash'], slot_index=slot['slot_index'],
                    receipt_path=receipt_log, remove_source=True,
                )
                self.assertTrue(rec['source_cleaned'])
                self.assertFalse(src_tar.exists())
                shard = root / f'shard_{slot["slot_index"]}.jsonl'
                hdr = dict(plan_obj, executed_slots=[slot['slot_index']])
                row = {
                    'slot_index': slot['slot_index'], 'task': slot['task'], 'arm': slot['arm'],
                    'repetition': slot['repetition'], 'status': 'submitted',
                    'submission': tar_name, 'submission_sha256': sha,
                }
                shard.write_text(json.dumps(hdr) + '\n' + json.dumps(row) + '\n', encoding='utf-8')
                shards.append(shard)

            att_path = root / 'ext.attempts.jsonl'
            att_lines = [
                json.dumps({
                    'type': 'attempt', 'plan_hash': plan_obj['plan_hash'],
                    'slot_index': s['slot_index'], 'task': s['task'], 'arm': s['arm'],
                    'repetition': s['repetition'], 'attempt': 1, 'status': 'submitted',
                })
                for s in plan_obj['schedule']
            ]
            att_path.write_text('\n'.join(att_lines) + '\n', encoding='utf-8')
            merged = root / 'merged_ext.jsonl'
            summary = merge_runs.merge_runs(
                plan_obj, shards, merged, submission_dir=host_subs,
                attempts_paths=[att_path], attempts_output=root / 'merged_ext.attempts.jsonl',
            )
            self.assertTrue(summary['complete'])
            self.assertTrue(summary['ledger_complete'])
            self.assertEqual(summary['grade_mode'], 'separate')
            self.assertEqual(len(receipt_log.read_text(encoding='utf-8').splitlines()), 2)


if __name__ == '__main__':
    unittest.main()
