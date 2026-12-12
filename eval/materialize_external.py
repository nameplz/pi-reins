"""Prepare private graders and public archives from already downloaded, pinned upstream sources.

Host-only. Do not copy the output's private directory into the OAuth runner.
"""
import argparse
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile

from external_trial import pack, sha256, unpack, validate_public
from swebench_contracts import contract_patch

ROOT = Path(__file__).resolve().parents[1]
VERIFIED_SHA256 = '030cfd7f2a704c4c0226e7f104c725a3b41230b1d3517f9c915ad7ea5be3fa25'
TERMINAL_SHA = '2fd12b88aafdd04a52c298e3940bcb189f9766d6'


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], timeout=30)


def normalize_swe_archive(src, dst, ident):
    if ident not in ('pylint-dev__pylint-8898', 'pytest-dev__pytest-10356'):
        dst.write_bytes(src.read_bytes())
        return
    with tarfile.open(src) as source, tarfile.open(dst, 'w:') as out:
        for item in source:
            if item.issym() and ident.startswith('pylint'):
                if not item.name.startswith('tests/functional/s/symlink/_binding/'):
                    raise ValueError('unexpected upstream symlink')
                continue
            out.addfile(item, source.extractfile(item) if item.isfile() else None)
        if ident.startswith('pytest'):
            data = b'version = "7.1.0.dev0"\nversion_tuple = (7, 1, 0, "dev0")\n'
            item = tarfile.TarInfo('src/_pytest/_version.py')
            item.size = len(data)
            out.addfile(item, io.BytesIO(data))


def prepare_swe(args, task, archive, rows):
    ident = task['id']
    row = rows[ident]
    if row['base_commit'] != task['source_commit'] or row['difficulty'] not in ('15 min - 1 hour', '1-4 hours', '>4 hours'):
        raise ValueError('wrong Verified row')
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / 'source.tar'
        src.write_bytes(git(args.sources / ident, 'archive', '--format=tar', task['source_commit']))
        normalize_swe_archive(src, archive, ident)
    regression = [x for x in row['PASS_TO_PASS'] if '[' not in x or x.endswith(']')]
    if ident == 'pydata__xarray-3993':
        prefixes = ('xarray/tests/test_dataarray.py::test_reduce', 'xarray/tests/test_dataset.py::test_reduce',
                    'xarray/tests/test_dataset.py::test_differentiate')
        regression = [x for x in regression if x.startswith(prefixes)][:16]
    elif ident in ('pydata__xarray-6992', 'pydata__xarray-6938', 'pydata__xarray-7229'):
        f2p_files = tuple({t.split('::')[0] for t in row['FAIL_TO_PASS']})
        regression = [x for x in regression if x.startswith(f2p_files)][:20]
    if not regression:
        raise ValueError('no regression checks')

    def patch_paths(patch):
        return [line.split(' b/')[-1] for line in patch.splitlines() if line.startswith('diff --git ')]

    from swebench_contracts import integrity_paths_for
    integrity_paths = list(integrity_paths_for(ident))
    pc_patch, pc_tests = contract_patch(ident)
    out = {'test_patch': row['test_patch'], 'reference_patch': row['patch'],
           'pass_to_pass': regression, 'fail_to_pass': row['FAIL_TO_PASS'],
           'gold_files': patch_paths(row['patch']),
           'immutable_paths': patch_paths(row['test_patch']) + ['pytest.ini', 'pyproject.toml', 'setup.cfg', 'tox.ini'],
           'protected_roots': ['testing/', 'tests/', 'xarray/tests/'],
           'restore_paths': integrity_paths,
           'integrity_critical_paths': integrity_paths}
    if pc_patch and pc_tests:
        out['public_contract_patch'] = pc_patch
        out['public_contract_tests'] = pc_tests
    return out


def prepare_terminal(args, task, archive):
    ident = task['id']
    if task['source_commit'] != TERMINAL_SHA:
        raise ValueError('wrong Terminal-Bench source revision')
    repo = args.sources / 'terminal-bench-2'

    def original(path):
        return git(repo, 'show', f'{TERMINAL_SHA}:{ident}/{path}')

    def relative(path):
        return original(path).decode().replace('/app/', './')

    if task['prompt'] != relative('instruction.md').strip():
        raise ValueError('public prompt not derived from pinned instruction')
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / 'work'
        work.mkdir()
        if ident == 'sqlite-db-truncate':
            (work / 'trunc.db').write_bytes(original('environment/trunc.db'))
        elif ident == 'log-summary-date-ranges':
            source = original('environment/log_generator_deterministic.py').replace(b'"/app/logs"', b'"logs"')
            generated = Path(tmp) / 'logs.tar'
            with generated.open('xb') as stream:
                subprocess.run(['docker', 'run', '--rm', '-i', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
                                '--security-opt', 'no-new-privileges', '--pids-limit', '64', '--memory', '256m',
                                '--tmpfs', '/tmp:rw,nosuid,nodev,size=32m,mode=1777', args.image,
                                'sh', '-ec', 'cd /tmp; python3 - >/dev/null; tar -cf - logs'],
                               input=source, stdout=stream, check=True, timeout=45)
            unpack(generated, work)
        immutable = sorted(p.relative_to(work).as_posix() for p in work.rglob('*') if p.is_file())
        pack(work, archive)
    tests = {'test_outputs.py': relative('tests/test_outputs.py')}
    if ident == 'cancel-async-tasks':
        tests['test.py'] = relative('tests/test.py')
    reference = relative('solution/solve.sh')
    if ident == 'log-summary-date-ranges':
        reference = reference.replace('apt-get update && apt-get install -y grep coreutils', '')
    (args.output / 'private' / (ident + '.sh')).write_text(reference)
    return {'immutable_paths': immutable, 'test_files': tests}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sources', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True, help='new host-only directory')
    parser.add_argument('--image', default='pi-reins-grader:v2')
    args = parser.parse_args()
    dataset = args.sources / 'verified.parquet'
    if sha256(dataset) != VERIFIED_SHA256:
        raise ValueError('Verified Parquet digest mismatch')
    import pyarrow.parquet as pq  # host-only dependency; not installed in the model runner

    rows = {row['instance_id']: row for row in pq.read_table(dataset).to_pylist()}
    args.output.mkdir(mode=0o700)
    for name in ('archives', 'private'):
        (args.output / name).mkdir()
    for suite, prepare in [('swebench', lambda t, a: prepare_swe(args, t, a, rows)),
                           ('tbench', lambda t, a: prepare_terminal(args, t, a))]:
        manifest = (ROOT / 'eval' / (suite + '_subset.json')).read_bytes()
        tasks = json.loads(manifest)
        validate_public(tasks)
        for task in tasks:
            archive = args.output / 'archives' / task['archive']
            private = prepare(task, archive)
            if sha256(archive) != task['archive_sha256']:
                raise ValueError('workspace digest mismatch: ' + task['id'])
            private['archive_sha256'] = task['archive_sha256']
            (args.output / 'private' / (task['id'] + '.json')).write_text(json.dumps(private, indent=2) + '\n')
        (args.output / (suite + '.json')).write_bytes(manifest)


if __name__ == '__main__':
    main()
