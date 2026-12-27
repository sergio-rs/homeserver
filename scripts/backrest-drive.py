#!/usr/bin/env python3
"""Update Backrest's stopped configuration with a second repository on another disk.

It holds a copy of everything: appdata (with Immich uploads), the personal folders, ~/Pictures
and, where a compose.override.yaml mounts them into Backrest, the Galician dubs, the books and the
manga. Losing either disk loses nothing. Runs inside a temporary Python container with only
Backrest's config folder writable; BACKREST_MOUNTS says what Backrest mounts and
LOCAL_BACKUP_DRIVE holds local/backup-drive.json, a person's own folders for the books' plan:
{"reading": {"paths": [...], "excludes": [...]}} (scripts/photos-init.py passes both).
"""
import copy
import json
import os
from pathlib import Path

REPO = 'media-drive'
URI = '/repos-drive/media-drive'
SCHEDULE = {'maxFrequencyHours': 24, 'clock': 'CLOCK_LAST_RUN_TIME'}
RETENTION = {'policyTimeBucketed': {'daily': 7, 'weekly': 4, 'monthly': 6}}


def mounted(path, mounts):
    return any(mount == path or mount.startswith(path + '/') for mount in mounts)


def update(config, mounts=(), own=None):
    own = (own or {}).get('reading', {})
    repos = config['repos']
    if not any(repo['id'] == REPO for repo in repos):
        # Same password and maintenance policies as the NVMe repository: one secret to keep.
        source = next(repo for repo in repos if repo['id'] == 'local-nvme')
        repo = {key: copy.deepcopy(value) for key, value in source.items() if key != 'guid'}
        repo.update({'id': REPO, 'uri': URI, 'autoInitialize': True})
        repos.append(repo)
    plans = config['plans']
    if not any(plan['id'] == 'appdata-drive' for plan in plans):
        # Same paths, excludes and database dump hook as the NVMe copy.
        plan = copy.deepcopy(next(plan for plan in plans if plan['id'] == 'appdata'))
        plan.update({'id': 'appdata-drive', 'repo': REPO})
        plans.append(plan)
    personal = next((plan for plan in plans if plan['id'] == 'personal-drive'), None)
    if personal and not any(plan['id'] == 'personal-drive-copy' for plan in plans):
        # The personal folders and the NVMe repository share a disk on a single-disk server.
        plan = copy.deepcopy(personal)
        plan.update({'id': 'personal-drive-copy', 'repo': REPO})
        plans.append(plan)
    if not any(plan['id'] == 'pictures' for plan in plans):
        plans.append({'id': 'pictures', 'repo': REPO, 'paths': ['/sources/pictures'],
                      'iexcludes': ['Thumbs.db', 'desktop.ini', '.DS_Store'],
                      'schedule': SCHEDULE, 'retention': RETENTION, 'skipIfUnchanged': True})
    if mounted('/sources/galego', mounts) and not any(plan['id'] == 'galego' for plan in plans):
        # TVG recordings fans keep on archive.org, which may disappear: every snapshot is kept,
        # so a file deleted by mistake can still be restored years later. Downloads in progress
        # (.part) are left out.
        plans.append({'id': 'galego', 'repo': REPO, 'paths': ['/sources/galego'],
                      'iexcludes': ['*.part'], 'schedule': SCHEDULE,
                      'retention': {'policyKeepAll': True}, 'skipIfUnchanged': True})
    reading = [path for path in ['/sources/reading', *own.get('paths', [])] if mounted(path, mounts)]
    if reading and not any(plan['id'] == 'reading' for plan in plans):
        # Books checked one by one, and the folders a person adds to them in local/backup-drive.json.
        plans.append({'id': 'reading', 'repo': REPO, 'paths': reading,
                      'excludes': own.get('excludes', []),
                      'schedule': SCHEDULE, 'retention': RETENTION, 'skipIfUnchanged': True})
    if mounted('/sources/manga', mounts) and not any(plan['id'] == 'manga' for plan in plans):
        # Hundreds of GB that never change: a snapshot more costs nothing, but a volume replaced
        # or deleted stays in the repository for as long as a snapshot holds it, so a month.
        # Off until the disk has room for the first copy: turn the schedule on in Backrest's page.
        plans.append({'id': 'manga', 'repo': REPO, 'paths': ['/sources/manga'],
                      'schedule': {'disabled': True, 'clock': 'CLOCK_LAST_RUN_TIME'},
                      'retention': {'policyTimeBucketed': {'daily': 7, 'weekly': 4}}, 'skipIfUnchanged': True})


    # On another machine (make backup-remote) it only takes additions: a plan that deletes would fail.
    if next(repo for repo in repos if repo['id'] == REPO)['uri'].startswith('rest:'):
        for plan in plans:
            if plan['repo'] == REPO:
                plan['retention'] = {'policyKeepAll': True}


def main():
    path = Path('/config/config.json')
    config = json.loads(path.read_text())
    before = json.dumps(config, sort_keys=True)
    update(config, os.environ.get('BACKREST_MOUNTS', '').split(':'), json.loads(os.environ.get('LOCAL_BACKUP_DRIVE') or '{}'))
    if json.dumps(config, sort_keys=True) == before:
        print('Backrest media-drive repository already configured.')
        return
    backup = path.with_name('config.pre-drive.json')
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
        backup.chmod(0o600)
    config['modno'] += 1
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(config, indent=2) + '\n')
    tmp.chmod(0o600)
    tmp.replace(path)
    print('Backrest now backs up to the second disk: ' + ', '.join(plan['id'] for plan in config['plans'] if plan['repo'] == REPO) + '.')


if __name__ == '__main__':
    main()
