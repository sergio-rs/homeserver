#!/usr/bin/env python3
"""Tell the phone when a backup fails or falls behind (docs/runbook.md, "Backups").

    scripts/backup-watch.py status   each plan's last finished backup and what is wrong (exit 1 then)
    scripts/backup-watch.py watch    what the hourly timer runs: one phone alert that lists what is
                                     wrong, sent again when the list changes, and one when it is empty

Everything comes from Backrest's own record of its runs:

- failed: a plan's newest finished backup ended in an error (its hook's error included), or a
  repository's newest check or prune did;
- not copied: a database scripts/database-copies.sh couldn't copy before the last snapshot (it is
  locked or damaged, or the disk is full). The backup itself went on;
- behind: no backup of a plan finished within BACKUP_MAX_AGE_DAYS (2; the plans run daily). A run
  that found nothing changed counts, as it reached the repository to find out. A new plan has that
  long to make its first backup;
- Backrest hasn't answered for that long, so nothing says whether the backups run.

A plan whose schedule is off isn't watched, and the offsite repository has its own watch
(scripts/offsite-backup.py). State in $STATE_DIRECTORY; run by the timer that
scripts/bootstrap-host.sh installs.
"""
import argparse
import json
import os
import runpy
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / 'scripts/ntfy.py'))
offsite = runpy.run_path(str(ROOT / 'scripts/offsite-backup.py'))
# How a finished run ended: True made what it was for. A warning is a snapshot with a file it
# couldn't read; a cancelled or still running one says nothing.
ENDED = {'STATUS_SUCCESS': True, 'STATUS_WARNING': True, 'STATUS_ERROR': False}
MAINTENANCE = {'operationCheck': 'check', 'operationPrune': 'prune'}


def max_age(env):
    return float(env.get('BACKUP_MAX_AGE_DAYS') or 2) * 86400


def finished(operations, kind):
    """The finished runs of one kind, oldest first: [(ended in seconds, worked, its message)]."""
    return sorted((int(op['unixTimeEndMs']) / 1000, ENDED[op['status']], (op.get('displayMessage') or '').strip())
                  for op in operations if kind in op and op.get('status') in ENDED and op.get('unixTimeEndMs'))


def failure(runs):
    """Why the newest run failed, or None when it worked (or there is none)."""
    if not runs or runs[-1][1]:
        return None
    return (runs[-1][2].splitlines() or ['no message'])[0][:200]


def not_copied(env):
    """What scripts/database-copies.sh couldn't copy: {"the copy of <database>": why}."""
    try:
        lines = (Path(env['APPDATA_DIR']) / 'backrest/databases/failed.txt').read_text().splitlines()
    except (OSError, KeyError):  # no backup yet since it exists
        return {}
    return {f'the copy of {name}': why for name, why in (line.split(': ', 1) for line in lines if ': ' in line)}


def report(env, api=None):
    """{"plans": {id: when its newest backup finished or None}, "failed": {what: why},
    "unknown": why nothing can be said, when it can't}."""
    api = api or offsite['backrest']
    plans, failed = {}, not_copied(env)
    try:
        config = api('GetConfig', {}, env)
        for plan in config.get('plans', []):
            if plan.get('repo') == offsite['REPO'] or (plan.get('schedule') or {'disabled': True}).get('disabled'):
                continue
            runs = finished(api('GetOperations', {'selector': {'planId': plan['id']}, 'lastN': 200}, env)
                            .get('operations', []), 'operationBackup')
            plans[plan['id']] = max((ended for ended, worked, _ in runs if worked), default=None)
            if failure(runs):
                failed[plan['id']] = failure(runs)
        for repo in config.get('repos', []):
            if repo['id'] == offsite['REPO']:
                continue
            operations = api('GetOperations', {'selector': {'repoGuid': repo['guid'], 'planId': '_system_'},
                                               'lastN': 50}, env).get('operations', [])
            for kind, name in MAINTENANCE.items():
                if failure(finished(operations, kind)):
                    failed[f"the {name} of {repo['id']}"] = failure(finished(operations, kind))
    except (OSError, ValueError, KeyError, StopIteration, IndexError, subprocess.SubprocessError):
        return {'plans': {}, 'failed': {}, 'unknown': "Backrest doesn't answer"}
    return {'plans': plans, 'failed': failed, 'unknown': None}


def problems(found, first, now, limit):
    """{what: a line about it} for what failed and for each plan behind. first: {plan: when the
    watch first saw it}, which a plan without a backup yet is counted from."""
    lines = {what: f"{what} failed: {why}" for what, why in found['failed'].items()}
    for plan, ended in found['plans'].items():
        if plan not in lines and now - (ended or first.get(plan, now)) > limit:
            lines[plan] = (f"{plan}: its last backup finished {ntfy['duration'](now - ended)} ago" if ended
                           else f"{plan}: no backup has finished yet")
    return lines


def watch_plans(found, state, now, limit, env=None):
    """(alerts, new state) for one run of the timer."""
    if found['unknown']:
        silent = state.get('silent') or now
        lines = {'backrest': f"{found['unknown']}, so nothing says whether the backups run."} if now - silent > limit else None
        first = state.get('first', {})
    else:
        silent = None
        first = {plan: state.get('first', {}).get(plan, now) for plan in found['plans']}
        lines = problems(found, first, now, limit)
    alerted = state.get('alerted', [])
    if lines is None:  # No answer yet, for less than the limit: what was said stands.
        return [], {'first': first, 'silent': silent, 'alerted': alerted}
    alerts = []
    if lines and sorted(lines) != alerted:
        title = 'A backup failed' if found['failed'] else 'The backups are behind'
        alerts.append(ntfy['message'](
            title, '\n'.join('- ' + line for _, line in sorted(lines.items()))
            + ('' if found['unknown'] else "\nBackrest's page shows each run's log."), 4, tags=['floppy_disk'], click=ntfy['link']('backup', env=env), sequence='backup-watch'))
    elif not lines and alerted:
        alerts.append(ntfy['message']('The backups work again', 'Every plan has a backup newer than '
                                      f"{ntfy['duration'](limit)}, and the last runs worked.", 2,
                                      tags=['white_check_mark'], sequence='backup-watch'))
    return alerts, {'first': first, 'silent': silent, 'alerted': sorted(lines)}


def state_file():
    folder = Path(os.environ.get('STATE_DIRECTORY') or
                  Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'homeserver-backup-watch')
    folder.mkdir(parents=True, exist_ok=True)
    return folder / 'state.json'


def watch(env):
    path = state_file()
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        state = {}
    now = time.time()
    alerts, new = watch_plans(report(env), state, now, max_age(env), env)
    for alert in alerts:
        ntfy['send'](alert, env)  # not sent: the state stays, and the next run tries again
    path.write_text(json.dumps(new))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=['status', 'watch'])
    args = parser.parse_args()
    env = ntfy['load_env']()
    if args.action == 'watch':
        return watch(env)
    found, now = report(env), time.time()
    for plan, ended in found['plans'].items():
        print(f"{plan}: " + (time.strftime('%Y-%m-%d %H:%M', time.localtime(ended)) if ended else 'never'))
    lines = [found['unknown']] if found['unknown'] else list(problems(found, {}, now, max_age(env)).values())
    print('\n'.join(lines))
    sys.exit(1 if lines else 0)


if __name__ == '__main__':
    main()
