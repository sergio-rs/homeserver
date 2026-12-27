#!/usr/bin/env python3
"""Update Backrest's stopped configuration for consistent Immich backups.

Runs inside a temporary Python container with only Backrest's config folder writable.
"""
import json
from pathlib import Path

EXCLUDES = ['/sources/appdata/immich/postgres', '/sources/appdata/immich/model-cache',
            '/sources/appdata/immich/database-backups/.immich.*']
HOOK = {'conditions': ['CONDITION_SNAPSHOT_START'], 'onError': 'ON_ERROR_FATAL',
        'actionCommand': {'command': '/hooks/immich-dump.sh'}}


def update(config):
    # appdata-drive too: where the first repository is gone, it is the only plan with Immich's data.
    for plan in config['plans']:
        if plan['id'] not in ('appdata', 'appdata-drive'):
            continue
        for value in EXCLUDES:
            if value not in plan.setdefault('excludes', []):
                plan['excludes'].append(value)
        if HOOK not in plan.setdefault('hooks', []):
            plan['hooks'].append(HOOK)


def main():
    path = Path('/config/config.json')
    config = json.loads(path.read_text())
    before = json.dumps(config, sort_keys=True)
    update(config)
    if json.dumps(config, sort_keys=True) == before:
        print('Backrest photo backup hook already configured.')
        return
    backup = path.with_name('config.pre-immich.json')
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
        backup.chmod(0o600)
    config['modno'] += 1
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(config, indent=2) + '\n')
    tmp.chmod(0o600)
    tmp.replace(path)
    print('Backrest appdata plan now dumps the Immich database before snapshotting.')


if __name__ == '__main__':
    main()
