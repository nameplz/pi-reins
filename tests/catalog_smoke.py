"""Verify Pi's live public model catalog with no real credential or model request."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    pi = shutil.which(os.environ.get('PI_BIN', 'pi'))
    if not pi:
        raise SystemExit('Pi not found; install Pi 1.9.1 or set PI_BIN')
    with tempfile.TemporaryDirectory(prefix='reins-catalog-') as folder:
        root = Path(folder)
        home, agent, work = (root / name for name in ('home', 'agent', 'work'))
        for path in (home, agent, work):
            path.mkdir()
        env = {'PATH': os.environ.get('PATH', os.defpath), 'HOME': str(home),
               'PI_CODING_AGENT_DIR': str(agent)}
        version = subprocess.check_output([pi, '--offline', '-ne', '--version'], cwd=work, env=env, timeout=10)
        assert version.strip() == b'1.9.1', 'expected Pi 1.9.1'
        # This literal only marks the provider as configured. Pi's provider-wide catalog
        # comes from pi.dev with no Authorization header; the test never asks for inference.
        subprocess.run([pi, 'update', '--models'], cwd=work, timeout=25, check=True,
                       env={**env, 'OPENAI_API_KEY': 'reins-catalog-placeholder-not-a-key'})
        auth = agent / 'auth.json'
        assert not auth.exists() or json.loads(auth.read_text(encoding='utf-8')) == {}
        store = json.loads((agent / 'models-store.json').read_text(encoding='utf-8'))
        entry = store.get('providers', store).get('openai', {})
        assert isinstance(entry.get('models'), list) and entry['models'], 'no public OpenAI catalog data persisted'
        print(f"PASS live OpenAI public catalog: {len(entry['models'])} entries; no real credentials")


if __name__ == '__main__':
    main()
