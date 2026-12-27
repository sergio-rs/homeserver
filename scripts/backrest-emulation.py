#!/usr/bin/env python3
"""Add emulator recovery/library plans to Backrest's stopped configuration."""
import copy
import json
from pathlib import Path


def update(config):
    drive = next((repo for repo in config['repos'] if repo['id'] == 'media-drive'), None)
    if drive is None:
        raise ValueError('Configure the separate backup disk first')
    # On another machine the server can't delete: that machine thins it out (backrest-offsite.py).
    remote = drive.get('uri', '').startswith('rest:')
    definitions = {
        'emulation-recovery': ['/sources/emulation/bios', '/sources/emulation/installers',
                               '/sources/emulation/devices'],
        'emulation-games': ['/sources/emulation/games', '/sources/emulation/ports'],
    }
    for name, paths in definitions.items():
        if any(plan['id'] == name for plan in config['plans']):
            continue
        config['plans'].append({
            'id': name, 'repo': 'media-drive', 'paths': paths,
            # Enable explicitly once the first upload has been verified. This also
            # prevents startup from racing an incomplete first library transfer.
            'schedule': {'disabled': True, 'clock': 'CLOCK_LAST_RUN_TIME'},
            'retention': {'policyKeepAll': True} if remote else
                         {'policyTimeBucketed': {'daily': 7, 'weekly': 4, 'monthly': 6}},
            'skipIfUnchanged': True,
        })


def main():
    path = Path('/config/config.json')
    config = json.loads(path.read_text())
    before = copy.deepcopy(config)
    update(config)
    if config == before:
        print('Emulation backup plans already configured.')
        return
    backup = path.with_name('config.pre-emulation.json')
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
        backup.chmod(0o600)
    config['modno'] += 1
    temp = path.with_suffix('.emulation.tmp')
    temp.write_text(json.dumps(config, indent=2) + '\n')
    temp.chmod(0o600)
    temp.replace(path)
    print('Added emulation-recovery and emulation-games on the USB backup repository.')


if __name__ == '__main__':
    main()
