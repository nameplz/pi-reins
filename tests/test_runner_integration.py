#!/usr/bin/env python3
"""Docker/dockerignore consistency and end-to-end offline runner integration tests (P0-7, P2-4)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'eval'))

import merge_runs
import plan as plan_mod
import report as rep


def _write_exec(path: Path, content: str) -> Path:
    path.write_text(content, encoding='utf-8')
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class RunnerIntegrationTests(unittest.TestCase):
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

        # Grader-only files MUST NOT enter the OAuth runner image
        self.assertNotIn('eval/swebench_contracts.py', copied_sources)
        self.assertNotIn('eval/swebench_contracts.py', allowed)
        self.assertNotIn('eval/external_grade.py', copied_sources)

        # Compose defaults to target: runner and 512m /tmp tmpfs
        self.assertIn('target: runner', compose)
        self.assertIn('size=512m', compose)
        self.assertIn('profiles: [project]', compose)

    def test_end_to_end_plan_stub_shards_merge_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / 'pi_agent'
            agent_dir.mkdir()
            (agent_dir / 'auth.json').write_text('{"oauth": true}\n', encoding='utf-8')

            codex_home = root / 'codex_home'
            codex_home.mkdir()

            # Stub Pi 1.9.1 CLI
            fake_pi = _write_exec(root / 'fake-pi', f'''#!{sys.executable}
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
# Solve smoke task cleanly by editing solution.py
sol = pathlib.Path('solution.py')
if sol.exists():
    txt = sol.read_text(encoding='utf-8')
    sol.write_text(txt.replace('return a - b', 'return a + b'), encoding='utf-8')
events = [
    {{'type': 'session', 'id': 'sess-1'}},
    {{'type': 'tool_execution_start', 'toolCallId': 'c1', 'toolName': 'bash', 'args': {{'command': 'python3 -B check.py'}}}},
    {{'type': 'tool_execution_end', 'toolCallId': 'c1', 'toolName': 'bash', 'isError': False,
      'result': {{'content': [{{'type': 'text', 'text': 'reins:visible-check-passed\\n'}}]}}}},
    {{'type': 'message_end', 'message': {{'role': 'assistant', 'stopReason': 'stop',
      'usage': {{'input': 1000, 'output': 200, 'cacheRead': 500, 'cacheWrite': 0, 'totalTokens': 1700}}}}}},
    {{'type': 'agent_settled', 'aborted': False}},
]
for e in events:
    print(json.dumps(e))
''')

            # Stub Codex 0.174.0 CLI
            fake_codex = _write_exec(root / 'fake-codex', f'''#!{sys.executable}
import json, pathlib, sys
args = sys.argv[1:]
if '--version' in args:
    print('codex-cli 0.174.0')
    sys.exit(0)
if args[:2] == ['login', 'status']:
    print('Logged in using ChatGPT')
    sys.exit(0)
sol = pathlib.Path('solution.py')
if sol.exists():
    txt = sol.read_text(encoding='utf-8')
    sol.write_text(txt.replace('return a - b', 'return a + b'), encoding='utf-8')
events = [
    {{'type': 'thread.started', 'thread_id': 'th-1'}},
    {{'type': 'item.started', 'item': {{'id': 'i1', 'type': 'command_execution', 'command': 'python3 -B check.py'}}}},
    {{'type': 'item.completed', 'item': {{'id': 'i1', 'type': 'command_execution', 'command': 'python3 -B check.py',
      'exit_code': 0, 'status': 'completed', 'aggregated_output': 'reins:visible-check-passed\\n'}}}},
    {{'type': 'turn.completed', 'usage': {{'input_tokens': 1500, 'cached_input_tokens': 500, 'output_tokens': 250}}}},
]
for e in events:
    print(json.dumps(e))
''')

            # 1. Create canonical plan with --plan-only (zero auth/model calls)
            plan_path = root / 'plan.json'
            proc_plan = subprocess.run([
                sys.executable, str(ROOT / 'eval/run.py'),
                '--model', 'openai-codex/gpt-6.2-sol',
                '--thinking', 'medium',
                '--suite', 'smoke',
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
            self.assertGreaterEqual(total_slots, 2)

            # 2. Run shard 0 and shard 1..N-1 separately against plan.json
            part1 = root / 'part1.jsonl'
            part2 = root / 'part2.jsonl'
            att1 = root / 'att1.jsonl'
            att2 = root / 'att2.jsonl'

            common = [
                sys.executable, str(ROOT / 'eval/run.py'),
                '--pi', str(fake_pi),
                '--codex', str(fake_codex),
                '--agent-dir', str(agent_dir),
                '--codex-home', str(codex_home),
                '--model', 'openai-codex/gpt-6.2-sol',
                '--thinking', 'medium',
                '--suite', 'smoke',
                '--split', 'dev',
                '--repeats', '1',
                '--candidate', 'codex',
                '--seconds', '30',
                '--plan', str(plan_path),
                '--confirm-isolated-and-authorized',
            ]
            r1 = subprocess.run([*common, '--slot-index', '0', '--output', str(part1), '--attempts-output', str(att1)],
                                capture_output=True, text=True, check=False)
            self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
            rest_spec = f'1-{total_slots - 1}' if total_slots > 2 else '1'
            r2 = subprocess.run([*common, '--slot-index', rest_spec, '--output', str(part2), '--attempts-output', str(att2)],
                                capture_output=True, text=True, check=False)
            self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)

            # 3. Merge shards and verify complete canonical plan
            merged = root / 'merged.jsonl'
            merged_att = root / 'merged_attempts.jsonl'
            summary = merge_runs.merge_runs(
                plan_obj, [part1, part2], merged,
                attempts_paths=[att1, att2], attempts_output=merged_att,
            )
            self.assertTrue(summary['complete'])
            self.assertEqual(summary['merged_slots'], total_slots)
            self.assertEqual(summary['merged_attempts'], total_slots)

            # 4. Report with Decimal cost, P90, coverage, and 4-axis paired comparison
            records = [json.loads(line) for line in merged.read_text(encoding='utf-8').splitlines() if line.strip()]
            att_records = [json.loads(line) for line in merged_att.read_text(encoding='utf-8').splitlines() if line.strip()]
            rep_data = rep.report(records, attempts=att_records)
            self.assertEqual(rep_data['decision'], 'head_to_head_comparison_complete')
            self.assertEqual(rep_data['coverage']['planned_pairs'], total_slots // 2)
            self.assertEqual(rep_data['attempts']['total_attempts'], total_slots)
            self.assertIsNotNone(rep_data['arms']['stock']['api_equivalent_cost_usd'])
            self.assertIsNotNone(rep_data['arms']['codex']['api_equivalent_cost_usd'])


if __name__ == '__main__':
    unittest.main()
