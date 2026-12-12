"""Host-side handoff: send one submission at a time to an offline Docker grader."""
import argparse
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile

from external_trial import MAX_BYTES, sha256, validate_public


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
    parser.add_argument('--image', default='pi-reins-grader:v2')
    args = parser.parse_args()
    manifest_bytes = args.manifest.read_bytes()
    tasks = json.loads(manifest_bytes)
    validate_public(tasks)
    header, *rows = map(json.loads, args.metrics.read_bytes().splitlines())
    suite = header['suite']
    if (suite not in ('swebench', 'tbench') or header.get('grade_mode') != 'separate'
            or sha256(args.manifest) != header['fixtures_sha256']):
        raise ValueError('graded batch does not match public submissions')
    by_id = {t['id']: t for t in tasks}
    with args.output.open('x') as report:
        print(json.dumps(header), file=report, flush=True)
        for row in rows:
            if row['status'] != 'submitted':
                print(json.dumps(row), file=report, flush=True)
                continue
            task = by_id[row['task']]
            ident = task['id']
            supported = [('stock',), ('stock', 'behavior_probe'), ('stock', 'diff_reviewer'),
                         ('stock', 'contract_check'), ('stock', 'codex')]
            arms = tuple(header.get('arms', ('stock',)))
            max_rep = 5 if arms == ('stock', 'codex') else (2 if len(arms) == 2 else 1)
            if (arms not in supported or row['arm'] not in arms or type(row['repetition']) is not int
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
                result = subprocess.run([
                    'docker', 'run', '--rm', '-i', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
                    '--security-opt', 'no-new-privileges', '--pids-limit', '96', '--cpus', '1', '--memory', '768m',
                    '--tmpfs', '/tmp:rw,nosuid,nodev,size=320m,mode=1777', args.image,
                    'sh', '-ec', 'mkdir /tmp/input; tar -xf - -C /tmp/input; '
                    'exec python3 eval/external_grade.py --root /tmp/input --suite "$1"', 'sh', suite,
                ], stdin=bundle, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=195, check=False)
            if result.returncode:
                graded = {'status': 'grader_invalid', 'failure_category': 'grader_invalid'}
            else:
                _, graded = map(json.loads, result.stdout.splitlines())
                if graded['task'] != ident:
                    raise ValueError('grader row mismatch')
            row.update(status=graded['status'], failure_category=graded['failure_category'])
            for field in ('restored_test_paths', 'upstream_status', 'upstream_failure_category',
                          'public_contract_status', 'public_contract_failure_category'):
                if field in graded:
                    row[field] = graded[field]
            row.pop('submission', None)
            row.pop('submission_sha256', None)
            print(json.dumps(row), file=report, flush=True)


if __name__ == '__main__':
    main()
