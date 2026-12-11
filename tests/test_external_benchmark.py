import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'eval'))
from external_trial import (merge_review_usage, pack, REVIEW_KIND, sha256, unpack, validate_pair_plan,
                            validate_public, validate_reviewer_plan)
from external_grade import restore_workspace_tests, verdict


class ExternalBenchmarkTests(unittest.TestCase):
    def test_manifest_cannot_carry_hidden_tests_or_paths(self):
        task = {'id': 'unit-fixture', 'split': 'dev', 'archive': 'unit-fixture.tar',
                'archive_sha256': '0' * 64, 'prompt': 'A user request.', 'source_commit': '1' * 40}
        validate_public([task])
        for invalid in (dict(task, test_patch='private'), dict(task, archive='../x'), dict(task, id='../x')):
            with self.assertRaises(ValueError):
                validate_public([invalid])

    def test_paired_plan_requires_two_matched_stock_failures(self):
        task = {'id': 'fixture', 'archive_sha256': '0' * 64, 'prompt': 'Fix order.'}
        row = {'task': 'fixture', 'archive_sha256': task['archive_sha256'],
               'prompt_sha256': hashlib.sha256(task['prompt'].encode()).hexdigest(),
               'model': 'openai/example', 'thinking': 'medium', 'seconds': 300, 'arm': 'stock',
               'status': 'grade_failed', 'failure_category': 'partial_fix', 'oracle': 'public_precedence',
               'submission_sha256': 'a' * 64, 'batch_sha256': 'b' * 64}
        rows = [row, dict(row, batch_sha256='c' * 64)]
        validate_pair_plan([task], rows, 'openai/example', 'medium', 300)
        for invalid in ([row, row], [row, dict(rows[1], status='pass')], [row, dict(rows[1], seconds=120)]):
            with self.assertRaises(ValueError):
                validate_pair_plan([task], invalid, 'openai/example', 'medium', 300)

    def test_diff_reviewer_requires_two_reproduced_failures_for_each_selected_task(self):
        tasks = [{'id': name, 'archive_sha256': '0' * 64, 'prompt': 'Repair behavior.'}
                 for name in ('pytest-dev__pytest-10356', 'xarray-example')]
        rows = [dict(task=t['id'], archive_sha256=t['archive_sha256'],
                     prompt_sha256=hashlib.sha256(t['prompt'].encode()).hexdigest(), model='openai/example',
                     thinking='medium', seconds=300, arm='stock', status='grade_failed', failure_category='partial_fix',
                     batch_sha256=h * 64, submission_sha256='a' * 64) for t in tasks for h in ('b', 'c')]
        config = ('openai/example', 'medium', 300)
        validate_reviewer_plan(tasks, rows, *config)
        for selection, evidence in ((tasks[:1], rows[:2]), (tasks, rows[:3]),
                                    (tasks, rows[:3] + [dict(rows[3], status='grader_invalid')]),
                                    (tasks, rows[:3] + [rows[2]])):
            with self.assertRaises(ValueError):
                validate_reviewer_plan(selection, evidence, *config)

    def test_attempt_without_reviewer_token_usage_is_not_zero_cost(self):
        fields = ('input', 'output', 'totalTokens')
        marker = json.dumps(dict(type='custom', customType=REVIEW_KIND)).encode() + b'\n'
        main = dict(input=8, output=2, totalTokens=10)
        metrics = {'assistant_reported_tokens': main}
        merge_review_usage(metrics, marker, fields)
        self.assertEqual(metrics['diff_reviewer_attempts'], 1)
        self.assertEqual(metrics['assistant_reported_tokens'], dict.fromkeys(fields))
        with self.assertRaises(ValueError):
            merge_review_usage(metrics, marker * 2, fields)

    def test_snapshot_determinism_executable_mode_and_exclusive_output(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            work = root / 'work'
            work.mkdir()
            program = work / 'program'
            program.write_text('example\n')
            program.chmod(0o755)
            archive = root / 'archive.tar'
            digest = pack(work, archive)
            self.assertEqual(pack(work, root / 'second.tar'), digest)
            with self.assertRaises(FileExistsError):
                pack(work, archive)
            self.assertEqual(sha256(archive), digest)
            clean = root / 'clean'
            clean.mkdir()
            unpack(archive, clean)
            self.assertEqual((clean / 'program').read_bytes(), program.read_bytes())
            self.assertTrue((clean / 'program').stat().st_mode & 0o100)

    def test_extraction_rejects_escape_links_and_git(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            dest = root / 'dest'
            dest.mkdir()
            for name, kind in [('../escaped', tarfile.REGTYPE), ('symlink', tarfile.SYMTYPE),
                               ('.git/config', tarfile.REGTYPE)]:
                archive = root / 'bad.tar'
                with tarfile.open(archive, 'w') as tar:
                    member = tarfile.TarInfo(name)
                    member.type, member.linkname = kind, '../escaped'
                    tar.addfile(member, io.BytesIO(b'') if kind == tarfile.REGTYPE else None)
                with self.assertRaises(ValueError):
                    unpack(archive, dest)
                self.assertFalse((root / 'escaped').exists())

    def test_scoring_copy_restores_baseline_tests_without_losing_source_edit(self):
        with tempfile.TemporaryDirectory() as root:
            original, work = Path(root) / 'base', Path(root) / 'work'
            for path in (original, work):
                (path / 'tests').mkdir(parents=True)
            (original / 'tests/check.py').write_text('original')
            (work / 'tests/check.py').write_text('edited')
            (work / 'tests/added.py').write_text('new test')
            (work / 'module.py').write_text('source fix')
            restored = restore_workspace_tests(work, original, {'protected_roots': ['tests/']})
            self.assertEqual(restored, 2)
            self.assertEqual((work / 'tests/check.py').read_text(), 'original')
            self.assertFalse((work / 'tests/added.py').exists())
            self.assertEqual((work / 'module.py').read_text(), 'source fix')

    def test_verifier_collection_failure_is_not_model_failure(self):
        self.assertEqual(verdict('exited', 1, 'test_failed'), ('grade_failed', 'test_failed'))
        self.assertEqual(verdict('exited', 2, 'test_failed'), ('grader_invalid', 'grader_invalid'))
        self.assertEqual(verdict('timeout', None, 'test_failed'), ('grader_timeout', 'grader_timeout'))
