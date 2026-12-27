#!/usr/bin/env python3
"""Update Backrest's stopped configuration so the appdata plans skip Vaultwarden's live database.

The consistent copies in vaultwarden/backups (scripts/vaultwarden-backup.sh) are what gets backed
up; a copy of the live file taken while it's written may not open. Runs inside a temporary Python
container with only Backrest's config folder writable (make vault-backup).
"""
import json
from pathlib import Path

EXCLUDES = ['/sources/appdata/vaultwarden/data/db.sqlite3*', '/sources/appdata/vaultwarden/data/icon_cache',
            '/sources/appdata/vaultwarden/data/tmp']
PLANS = ('appdata', 'appdata-drive')


def update(config):
    for plan in config['plans']:
        if plan['id'] in PLANS:
            excludes = plan.setdefault('excludes', [])
            excludes.extend(value for value in EXCLUDES if value not in excludes)


def main():
    path = Path('/config/config.json')
    config = json.loads(path.read_text())
    before = json.dumps(config, sort_keys=True)
    update(config)
    if json.dumps(config, sort_keys=True) == before:
        print('Backrest already skips the live Vaultwarden database.')
        return
    backup = path.with_name('config.pre-vault.json')
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
        backup.chmod(0o600)
    config['modno'] += 1
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(config, indent=2) + '\n')
    tmp.chmod(0o600)
    tmp.replace(path)
    print('Backrest appdata plans now skip the live Vaultwarden database (its copies are kept).')


if __name__ == '__main__':
    main()
