"""Host-side handoff: send one submission at a time to an offline Docker grader (v3)."""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from external_trial import MAX_BYTES, sha256, validate_public
import plan as plan_mod


def add_bytes(tar, name, data):
    entry = tarfile.TarInfo(name)
    entry.size = len(data)
    tar.addfile(entry, io.BytesIO(data))


def add_archive(tar, root, name, digest, output_name):
    p = root / name
    if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_BYTES or sha256(p) != digest:
        raise ValueError('artifact missing or digest mismatch')
    entry = tarfile.TarInfo(output_name)
    entry.size = p.stat().st_size
    with p.open('rb') as f:
        tar.addfile(entry, f)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--archives', type=Path, required=True)
    parser.add_argument('--private', type=Path, required=True)
    parser.add_argument('--submissions', type=Path, required=True)
    parser.add_argument('--metrics', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--image', default='pi-reins-grader:v3')
    parser.add_argument('--row-timeout', type=int, default=330,
                        help='per-row Docker timeout in seconds (must cover up to 4 x 75s pytest groups)')
    args = parser.parse_args()
    manifest_bytes = args.manifest.read_bytes()
    tasks = json.loads(manifest_bytes)
    validate_public(tasks)
    header, *rows = map(json.loads, args.metrics.read_bytes().splitlines())
    suite = header['suite']
    if (suite not in ('swebench', 'tbench') or header.get('grade_mode') != 'separate'
            or sha256(args.manifest) != header['fixtures_sha256']):
        raise ValueError('graded batch does not match public submissions')
    is_v3_plan = header.get('plan_schema') == plan_mod.PLAN_SCHEMA
    if is_v3_plan:
        plan_mod.validate_plan(header)
    by_id = {t['id']: t for t in tasks}
    max_rep = header.get('repeats', 5)
    arms = tuple(header.get('arms', ('stock',)))

    with args.output.open('x', encoding='utf-8') as report:
        print(json.dumps(header), file=report, flush=True)
        for row in rows:
            # Allow re-grading submitted/grader_invalid/grader_timeout rows AND rows where only public_contract/upstream is invalid (#10, #13)
            needs_grading = (
                row.get('status') in ('submitted', 'grader_invalid', 'grader_timeout')
                or row.get('public_contract_status') in ('grader_invalid', 'grader_timeout')
                or row.get('upstream_status') in ('grader_invalid', 'grader_timeout')
            )
            if not needs_grading:
                print(json.dumps(row), file=report, flush=True)
                continue
            if is_v3_plan:
                plan_mod.validate_slot(row, header, require_slot_index=True)
            task = by_id[row['task']]
            ident = task['id']
            if (row['arm'] not in arms or type(row['repetition']) is not int
                    or not 1 <= row['repetition'] <= max_rep):
                raise ValueError('unsupported submitted arm or repetition')
            submission = f'{ident}-{row["repetition"]}-{row["arm"]}.tar'
            if row['submission'] != submission:
                raise ValueError('unexpected submission filename')
            private = json.loads((args.private / (ident + '.json')).read_bytes())
            private.pop('reference_patch', None)
            with tempfile.TemporaryFile() as bundle:
                with tarfile.open(fileobj=bundle, mode='w:') as tar:
                    add_bytes(tar, suite + '.json', manifest_bytes)
                    add_bytes(tar, 'private/' + ident + '.json', json.dumps(private).encode())
                    add_bytes(tar, 'submitted.jsonl', (json.dumps(header) + '\n' + json.dumps(row) + '\n').encode())
                    add_archive(tar, args.archives, task['archive'], task['archive_sha256'], 'archives/' + task['archive'])
                    add_archive(tar, args.submissions, submission, row['submission_sha256'], 'submissions/' + submission)
                bundle.seek(0)
                try:
                    result = subprocess.run([
                        'docker', 'run', '--rm', '-i', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
                        '--security-opt', 'no-new-privileges', '--pids-limit', '96', '--cpus', '1', '--memory', '768m',
                        '--tmpfs', '/tmp:rw,nosuid,nodev,size=512m,mode=1777', args.image,
                        'sh', '-ec', 'mkdir /tmp/input; tar -xf - -C /tmp/input; '
                        'exec python3 eval/external_grade.py --root /tmp/input --suite "$1"', 'sh', suite,
                    ], stdin=bundle, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=args.row_timeout, check=False)
                except subprocess.TimeoutExpired:
                    # Record grader_timeout on this row instead of crashing the batch (#24)
                    graded = {'status': 'grader_timeout', 'failure_category': 'grader_timeout'}
                else:
                    if result.returncode:
                        graded = {'status': 'grader_invalid', 'failure_category': 'grader_invalid'}
                    else:
                        out_lines = [ln for ln in result.stdout.splitlines() if ln.strip()]
                        if len(out_lines) < 2:
                            graded = {'status': 'grader_invalid', 'failure_category': 'empty_grader_output'}
                        else:
                            try:
                                _, graded = json.loads(out_lines[0]), json.loads(out_lines[1])
                            except ValueError:
                                graded = {'status': 'grader_invalid', 'failure_category': 'malformed_grader_output'}
                            else:
                                if (graded.get('task') != ident or graded.get('arm') != row['arm']
                                        or graded.get('repetition') != row['repetition']
                                        or (is_v3_plan and graded.get('slot_index') != row.get('slot_index'))):
                                    raise ValueError('grader row identity mismatch')
            row.update(status=graded['status'], failure_category=graded['failure_category'])
            for field in (
                'restored_test_paths',
                'scope_status',
                'integrity_status',
                'integrity_violations',
                'strict_status',
                'upstream_status',
                'upstream_failure_category',
                'upstream_report',
                'public_contract_status',
                'public_contract_failure_category',
                'public_contract_report',
                'verifier_report',
            ):
                if field in graded:
                    row[field] = graded[field]
            # Preserve submission & submission_sha256 for auditability and re-grading (#10)
            print(json.dumps(row), file=report, flush=True)


if __name__ == '__main__':
    main()
