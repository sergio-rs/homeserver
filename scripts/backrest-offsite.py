#!/usr/bin/env python3
"""Update Backrest's stopped configuration with a repository on another machine (make backup-offsite).

The repository is restic's rest-server in append-only mode on a computer in another building,
reached over Tailscale (docs/runbook.md, "A copy somewhere else"; scripts/offsite-host.sh sets that
computer up). This server can add snapshots there and can't remove one, so whoever takes over the
server can't erase its backups. That decides what goes in the config:

- the plans keep every snapshot and the repository is never pruned from here, as both would be
  refused. `scripts/offsite-host.sh prune` thins the snapshots out on the machine that holds them;
- the monthly check reads no pack data, which would download the repository over the link;
- the plans run at a fixed hour of the night, when the day's local backups are done and nobody
  streams over the home upload.

With "remote" (make backup-remote; docs/runbook.md, "The second copy on another machine") it adds nothing:
the second disk's own repository, media-drive, gets an address on another machine that already holds a
copy of it (BACKUP_REMOTE_URL, _USER and _PASSWORD), and its plans stop deleting, for the same reason.

Runs inside a temporary Python container with only Backrest's config folder writable. The address
and the login come from the environment (OFFSITE_REPO_URL, OFFSITE_REPO_USER, OFFSITE_REPO_PASSWORD
in .env) and are written again on every run, so a new password takes one `make backup-offsite`.
"""
import copy
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

REPO = 'offsite'
DRIVE = 'media-drive'  # scripts/backrest-drive.py's
# The plans copied there, where they exist: what can't be fetched again.
PLANS = 'appdata,personal-drive,pictures'
SCHEDULE = {'cron': '30 2 * * *', 'clock': 'CLOCK_LOCAL'}


def login(repo, url, user, password, key='OFFSITE_REPO'):
    """The repository's address and login, checked."""
    address = urlsplit(url.removeprefix('rest:'))
    if not url.startswith('rest:http') or not address.hostname:
        raise SystemExit(key + '_URL must look like rest:http://HOST:8000/USER/')
    if address.username or address.password:
        raise SystemExit(f'Keep the login out of {key}_URL (Backrest shows the address): {key}_USER and {key}_PASSWORD hold it.')
    if not user or not password:
        raise SystemExit(f'{key}_USER and {key}_PASSWORD must be set (./homeserver env set KEY -).')
    repo['uri'] = url
    # Sorted, as Backrest saves the list: a second run then finds nothing to change.
    repo['env'] = sorted([value for value in repo.get('env', []) if not value.startswith('RESTIC_REST_')] + [
        'RESTIC_REST_USERNAME=' + user, 'RESTIC_REST_PASSWORD=' + password])


def remote(config, url, user, password):
    """The second disk's repository on another machine: same repository, same history, other address."""
    repo = next((repo for repo in config['repos'] if repo['id'] == DRIVE), None)
    if repo is None:
        raise SystemExit(f'Backrest has no {DRIVE} repository (make backup-drive).')
    login(repo, url, user, password, 'BACKUP_REMOTE')
    repo['autoInitialize'] = False  # A wrong address must fail, not start an empty repository.
    repo['prunePolicy'] = {'schedule': {'disabled': True}}
    for plan in config['plans']:
        if plan['repo'] == DRIVE:
            plan['retention'] = {'policyKeepAll': True}


def update(config, url, user, password, plans=PLANS):
    login({}, url, user, password)
    repos = config['repos']
    repo = next((repo for repo in repos if repo['id'] == REPO), None)
    if repo is None:
        # The local repository's password: one secret to keep, and it never leaves this server
        # (the other machine stores only what restic encrypted with it).
        source = repos[0]
        repo = {'id': REPO, 'password': source['password'], 'autoInitialize': True, 'autoUnlock': True,
                'prunePolicy': {'schedule': {'disabled': True}},
                'checkPolicy': {'schedule': {'maxFrequencyDays': 30, 'clock': 'CLOCK_LAST_RUN_TIME'},
                                'structureOnly': True}}
        repos.append(repo)
    login(repo, url, user, password)
    existing = {plan['id'] for plan in config['plans']}
    for name in filter(None, (name.strip() for name in plans.split(','))):
        if name in existing and name + '-offsite' not in existing:
            plan = copy.deepcopy(next(plan for plan in config['plans'] if plan['id'] == name))
            plan.update({'id': name + '-offsite', 'repo': REPO, 'schedule': SCHEDULE,
                         'retention': {'policyKeepAll': True}})
            config['plans'].append(plan)


def main():
    path = Path('/config/config.json')
    config = json.loads(path.read_text())
    before = json.dumps(config, sort_keys=True)
    moving = sys.argv[1:] == ['remote']
    if moving:
        remote(config, *(os.environ.get('BACKUP_REMOTE_' + key, '') for key in ('URL', 'USER', 'PASSWORD')))
    else:
        update(config, os.environ.get('OFFSITE_REPO_URL', ''), os.environ.get('OFFSITE_REPO_USER', ''),
               os.environ.get('OFFSITE_REPO_PASSWORD', ''), os.environ.get('OFFSITE_PLANS') or PLANS)
    if json.dumps(config, sort_keys=True) == before:
        print(f"Backrest's {'media-drive' if moving else 'offsite'} repository is already configured.")
        return
    backup = path.with_name('config.pre-remote.json' if moving else 'config.pre-offsite.json')
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
        backup.chmod(0o600)
    config['modno'] += 1
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(config, indent=2) + '\n')
    tmp.chmod(0o600)
    tmp.replace(path)
    if moving:
        print('Backrest now keeps media-drive on the other machine, and never deletes from it.')
        return
    plans = [plan['id'] for plan in config['plans'] if plan['repo'] == REPO]
    print('Backrest now also backs up to the offsite repository, every night at 02:30: ' + ', '.join(plans) + '.')


if __name__ == '__main__':
    main()
