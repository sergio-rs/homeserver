#!/usr/bin/env python3
"""The offsite copy of the backups, seen from this server (docs/runbook.md, "A copy somewhere else").

    scripts/offsite-backup.py status [--json]   each offsite plan's last finished copy and its age
    scripts/offsite-backup.py watch             what the hourly timer runs: one phone alert when the
                                                newest copy is older than OFFSITE_MAX_AGE_DAYS (3),
                                                and one when copies arrive again
    scripts/offsite-backup.py drill [PATH]      restore test: PATH (a folder under /sources, by default
                                                Backrest's own config) from the newest offsite
                                                snapshot into a throwaway volume, compared with
                                                the folder as it is now, then removed

Everything here is off until OFFSITE_REPO_URL is set in .env. The age comes from Backrest's own
record of each plan (a run that found nothing changed counts: it reached the repository to find
out), and the oldest plan decides. The drill asks the repository itself, through Backrest's network
and with the server's append-only login, so it proves the path a real restore would take.
"""
import argparse
import base64
import json
import os
import runpy
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / 'scripts/ntfy.py'))
REPO = 'offsite'
DRILL_PATH = '/sources/appdata/backrest/config'


def load_env():
    return runpy.run_path(str(ROOT / 'scripts/arr-init.py'))['load_env']()


def max_age(env):
    return float(env.get('OFFSITE_MAX_AGE_DAYS') or 3) * 86400


def backrest(method, payload, env, timeout=30):
    """One call to Backrest's API, at its container's address."""
    info = json.loads(subprocess.run(['docker', 'inspect', 'backrest'], capture_output=True, text=True, check=True).stdout)[0]
    ip = next(n['IPAddress'] for n in info['NetworkSettings']['Networks'].values() if n.get('IPAddress'))
    auth = base64.b64encode((env['BACKREST_USER'] + ':' + env['BACKREST_PASSWORD']).encode()).decode()
    request = urllib.request.Request(f'http://{ip}:9898/v1.Backrest/{method}', data=json.dumps(payload).encode(),
                                     headers={'Content-Type': 'application/json', 'Authorization': 'Basic ' + auth})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as response:
        return json.load(response)


def last_copy(operations):
    """When the newest successful backup among a plan's operations ended (seconds), or None."""
    ended = [int(op['unixTimeEndMs']) / 1000 for op in operations
             if 'operationBackup' in op and op.get('status') == 'STATUS_SUCCESS' and op.get('unixTimeEndMs')]
    return max(ended, default=None)


def report(env, now, api=backrest):
    """{"plans": {id: ended or None}, "age": seconds since the oldest plan's last copy or None,
    "stale": bool, "problem": why nothing can be said, when it can't}."""
    try:
        config = api('GetConfig', {}, env)
        plans = [plan['id'] for plan in config.get('plans', []) if plan.get('repo') == REPO]
        if not plans:
            return {'plans': {}, 'age': None, 'stale': True, 'problem': "Backrest has no offsite plans yet"}
        copies = {plan: last_copy(api('GetOperations', {'selector': {'planId': plan}, 'lastN': 200}, env).get('operations', []))
                  for plan in plans}
    except (OSError, ValueError, KeyError, StopIteration, IndexError, subprocess.SubprocessError):
        return {'plans': {}, 'age': None, 'stale': True, 'problem': "Backrest doesn't answer"}
    age = None if None in copies.values() else now - min(copies.values())
    return {'plans': copies, 'age': age, 'stale': age is None or age > max_age(env), 'problem': None}


def problems(env, now=None, api=backrest, found=None):
    """What ./homeserver doctor lists for the offsite copy: [(level, message, fix)]. Nothing while
    OFFSITE_REPO_URL is empty."""
    if not env.get('OFFSITE_REPO_URL'):
        return []
    missing = [key for key in ('OFFSITE_REPO_USER', 'OFFSITE_REPO_PASSWORD') if not env.get(key)]
    if missing:
        return [('warn', f"Offsite copy: {' and '.join(missing)} not set yet",
                 ' && '.join(f'./homeserver env set {key} -' for key in missing) + ', then make backup-offsite')]
    found = found or report(env, now or time.time(), api)
    if found['problem'] == "Backrest doesn't answer":
        return [('warn', "Offsite copy: its age is unknown, as Backrest doesn't answer", './homeserver up')]
    if found['problem']:
        return [('warn', f"Offsite copy: {found['problem']}", 'make backup-offsite')]
    never = sorted(plan for plan, ended in found['plans'].items() if ended is None)
    if never:
        return [('warn', f"Offsite copy: {ntfy['names'](never)} never finished one",
                 'Backrest → the plan → Backup Now; the first copy takes hours')]
    age = ntfy['duration'](found['age'])
    if found['stale']:
        return [('warn', f"Offsite copy: the last one finished {age} ago (the limit is {ntfy['duration'](max_age(env))})",
                 "is the other machine on and reachable, with its disk plugged in or its cloud account working? Backrest's page shows the plan's error")]
    return [('info', f"Offsite copy: the last one finished {age} ago", '')]


def watch_plan(found, state, now, limit):
    """(alerts, new state) for one run of the timer. A repository that never got a copy has the
    limit to make its first, counted from the first run that saw it."""
    since = state.get('since') or now
    late = found['stale'] and (found['age'] is not None or now - since > limit)
    alerts = []
    if late and not state.get('alerted'):
        if found['problem']:
            what = f"{found['problem']}, so nothing says how old the offsite copy is."
        elif found['age'] is None:
            what = 'No offsite copy has finished yet.'
        else:
            what = f"The newest offsite copy finished {ntfy['duration'](found['age'])} ago."
        alerts.append(ntfy['message'](
            'The offsite backup is behind', what + ' The backups at home still run. Is the other machine on, with its '
            "disk plugged in or its cloud account working? ./homeserver doctor says more, and Backrest's page shows the plan's error.", 4,
            tags=['floppy_disk'], sequence='offsite-backup'))
    elif not late and state.get('alerted'):
        alerts.append(ntfy['message']('The offsite backup works again', 'A new copy reached the other machine.', 2,
                                      tags=['white_check_mark'], sequence='offsite-backup'))
    return alerts, {'since': since, 'alerted': late}


def state_file():
    folder = Path(os.environ.get('STATE_DIRECTORY') or
                  Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'homeserver-offsite-watch')
    folder.mkdir(parents=True, exist_ok=True)
    return folder / 'state.json'


def watch(env):
    path = state_file()
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        state = {}
    now = time.time()
    alerts, new = watch_plan(report(env, now), state, now, max_age(env))
    for alert in alerts:
        ntfy['send'](alert, env)  # not sent: the state stays, and the next run tries again
    path.write_text(json.dumps(new))


def drill(env, path):
    path = '/' + path.strip('/')
    config = backrest('GetConfig', {}, env)
    plan = next((plan['id'] for plan in config['plans'] if plan.get('repo') == REPO
                 and any(path == source or path.startswith(source.rstrip('/') + '/') for source in plan['paths'])), None)
    if not plan:
        raise SystemExit(f'No offsite plan backs up {path}.')
    info = json.loads(subprocess.run(['docker', 'inspect', 'backrest'], capture_output=True, text=True, check=True).stdout)[0]
    mount = max((m for m in info['Mounts'] if path == m['Destination'] or path.startswith(m['Destination'].rstrip('/') + '/')),
                key=lambda m: len(m['Destination']), default=None)
    if not mount:
        raise SystemExit(f"Backrest doesn't mount {path}, so there is nothing to compare with.")
    local = mount['Source'] + path[len(mount['Destination'].rstrip('/')):]
    # A container of Backrest's image in Backrest's network: its restic, and its way to the other
    # machine. The restored copy lands in a volume that goes with the container.
    script = ('restic restore latest --tag "plan:$PLAN" --include "$DRILL" --target /target --no-cache || exit 2; '
              'echo "Restored $(find "/target$DRILL" -type f | wc -l) files."; '
              'if diff -r "/target$DRILL" "$DRILL"; then echo "IDENTICAL to $LOCAL"; '
              'else echo "DIFFERENT from $LOCAL (changed since that snapshot, or damaged: the lines above say which files)"; exit 1; fi')
    result = subprocess.run(
        ['docker', 'run', '--rm', '--network', 'container:backrest', '--entrypoint', 'sh', '--volume', f'{local}:{path}:ro',
         '--volume', '/target', '--env', 'RESTIC_REPOSITORY', '--env', 'RESTIC_PASSWORD', '--env', 'RESTIC_REST_USERNAME',
         '--env', 'RESTIC_REST_PASSWORD', '--env', 'PLAN', '--env', 'DRILL', '--env', 'LOCAL', info['Config']['Image'], '-c', script],
        env={**os.environ, 'RESTIC_REPOSITORY': env['OFFSITE_REPO_URL'], 'RESTIC_PASSWORD': env['RESTIC_REPO_PASSWORD'],
             'RESTIC_REST_USERNAME': env['OFFSITE_REPO_USER'], 'RESTIC_REST_PASSWORD': env['OFFSITE_REPO_PASSWORD'],
             'PLAN': plan, 'DRILL': path, 'LOCAL': local})
    raise SystemExit(result.returncode)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=['status', 'watch', 'drill'])
    parser.add_argument('path', nargs='?', default=DRILL_PATH)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    env = load_env()
    if not env.get('OFFSITE_REPO_URL'):
        if args.action != 'watch':
            print('No offsite repository: OFFSITE_REPO_URL is empty in .env.')
        return
    if args.action == 'watch':
        watch(env)
    elif args.action == 'drill':
        drill(env, args.path)
    elif args.json:
        print(json.dumps(report(env, time.time())))
    else:
        found = report(env, time.time())
        for plan, ended in found['plans'].items():
            print(f"{plan}: " + (time.strftime('%Y-%m-%d %H:%M', time.localtime(ended)) if ended else 'never'))
        for _level, message, fix in problems(env, found=found):
            print(message + (f' ({fix})' if fix else ''))
        sys.exit(1 if found['stale'] else 0)


if __name__ == '__main__':
    main()
