#!/usr/bin/env python3
"""Load the emulation mount/plans, restarting only an idle Backrest container."""
import runpy
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    env = runpy.run_path(str(ROOT / 'scripts/arr-init.py'))['load_env']()
    source = Path(env.get('EMULATION_DIR', '/srv/emulation'))
    for relative in ['bios', 'installers', 'devices', 'ports']:
        if not (source / relative).is_dir():
            raise RuntimeError('Missing emulation source: ' + relative)
    subprocess.run(['docker', 'compose', 'config', '--quiet'], cwd=ROOT, check=True)
    subprocess.run(['docker', 'exec', 'backrest', 'sh', '-c',
                    'if pgrep -x restic >/dev/null; then echo "Backrest is busy"; exit 1; fi'], check=True)
    subprocess.run(['docker', 'compose', 'stop', 'backrest'], cwd=ROOT, check=True)
    try:
        subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--user', '0',
                        '--volume', str(Path(env['APPDATA_DIR']) / 'backrest/config') + ':/config',
                        '--volume', str(ROOT / 'scripts/backrest-emulation.py') + ':/configure.py:ro',
                        'python:3.13-alpine', 'python', '/configure.py'], check=True)
    finally:
        subprocess.run(['docker', 'compose', 'up', '-d', '--no-deps', 'backrest'], cwd=ROOT, check=True)


if __name__ == '__main__':
    main()
