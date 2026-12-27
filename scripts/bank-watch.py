#!/usr/bin/env python3
"""Tell the phone when a bank stops syncing in Sure, and before a bank's consent ends
(docs/runbook.md, "Money").

    scripts/bank-watch.py status   each bank's last finished sync, the day its consent ends and what
                                   is wrong (exit 1 then)
    scripts/bank-watch.py watch    what the hourly timer runs: one phone alert that lists the banks
                                   that stopped, sent again when the list changes, and one when it
                                   is empty; and one message per consent about to end

Everything comes from Sure's own database, read with psql in sure-postgres, so Rails never starts:

- stopped: no sync of a bank finished within FINANCE_SYNC_MAX_AGE_DAYS (1). One failed sync is
  noise, banks answer with an error now and then and the next sync works; a day without one
  isn't. With one sync a day in FINANCE_SYNC_TIMES, set 2: a day is then a single failed sync.
  A new connection has that long to finish its first sync.
- ending: a bank's consent ends within FINANCE_CONSENT_WARN_DAYS (7). Said once per consent, on
  the To do topic.

Only Enable Banking connections are read. Sure's database doesn't answer (the finance module is
off, or it restarts): nothing is said and what was said stands. State in $STATE_DIRECTORY; run by
the timer that scripts/bootstrap-host.sh installs.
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
DAY = 86400
# sure-schedule looks at the clock every five minutes and a sync takes a minute or two, so two
# syncs a day apart finish a few minutes more than a day apart.
SLACK = 3600
# A connection without a session was never authorized: it isn't a bank yet. The error is the
# newest failure since the last sync that finished.
QUERY = """
select coalesce(json_agg(b), '[]') from (
  select i.id, coalesce(nullif(i.aspsp_name, ''), nullif(i.institution_name, ''), i.name) as name,
         extract(epoch from i.created_at)::bigint as since,
         extract(epoch from i.session_expires_at)::bigint as expires,
         extract(epoch from ok.at)::bigint as synced, bad.error
  from enable_banking_items i
  left join lateral (select max(s.completed_at) as at from syncs s
                     where s.syncable_type = 'EnableBankingItem' and s.syncable_id = i.id
                       and s.status = 'completed') ok on true
  left join lateral (select s.error from syncs s
                     where s.syncable_type = 'EnableBankingItem' and s.syncable_id = i.id
                       and s.status = 'failed' and s.created_at > coalesce(ok.at, i.created_at)
                     order by s.created_at desc limit 1) bad on true
  where i.session_id is not null and not coalesce(i.scheduled_for_deletion, false)
  order by 2, 1) b
"""


def days(env, key, default):
    return float(env.get(key) or default) * DAY


def read(run=subprocess.run):
    """The banks: [{"id", "name", "since": when it was connected, "expires": when its consent
    ends or None, "synced": when its last sync finished or None, "error": why the newest one
    since failed or None}], times in seconds. None when Sure's database doesn't answer."""
    try:
        out = run(['docker', 'exec', 'sure-postgres', 'psql', '-U', 'sure_user', '-d', 'sure_production',
                   '-AtXq', '-v', 'ON_ERROR_STOP=1', '-c', QUERY],
                  capture_output=True, text=True, check=True, timeout=60).stdout
        return json.loads(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def day(seconds):
    """"Friday 12 March"."""
    return time.strftime('%A %-d %B', time.localtime(seconds))


def stopped(banks, now, limit):
    """{id: a line about it} for each bank without a finished sync within the limit."""
    lines = {}
    for bank in banks:
        if now - (bank['synced'] or bank['since']) <= limit + SLACK:
            continue
        if bank['expires'] and bank['expires'] <= now:
            line = f"its consent ended on {day(bank['expires'])}"
        else:
            line = (f"its last sync finished {ntfy['duration'](now - bank['synced'])} ago" if bank['synced']
                    else 'no sync has finished yet')
            if bank['error']:
                line += f" ({(bank['error'].splitlines() or [''])[0][:200]})"
        lines[bank['id']] = f"{bank['name']}: {line}"
    return lines


def ending(banks, now, warn):
    """The banks whose consent ends within the warning time, soonest first."""
    return sorted((b for b in banks if b['expires'] and now < b['expires'] <= now + warn),
                  key=lambda b: (b['expires'], b['name']))


def watch_banks(banks, state, now, limit, warn, env=None):
    """(alerts, new state) for one run of the timer."""
    if banks is None:
        return [], state
    names = {bank['id']: bank['name'] for bank in banks}
    click = ntfy['link']('finance', '/accounts', env=env)
    alerts = []
    lines = stopped(banks, now, limit)
    if lines and sorted(lines) != state.get('alerted', []):
        tried = any(b['id'] in lines and (b['error'] or (b['expires'] or now + 1) <= now) for b in banks)
        alerts.append(ntfy['message'](
            f"{names[next(iter(lines))]} stopped syncing" if len(lines) == 1 else f"{len(lines)} banks stopped syncing",
            '\n'.join('- ' + line for line in sorted(lines.values()))
            + (f"\nOpen the accounts page in Sure and press Reconnect on {'it' if len(lines) == 1 else 'each'}." if tried else
               "\nSure hasn't tried a sync since: `docker logs sure-schedule` says why."),
            4, tags=['bank'], click=click, sequence='bank-watch'))
    elif not lines and state.get('alerted'):
        alerts.append(ntfy['message']('The banks sync again', 'Every bank has a sync newer than '
                                      f"{ntfy['duration'](limit)}.", 2, tags=['white_check_mark'],
                                      sequence='bank-watch'))
    warned = state.get('warned', {})
    soon = ending(banks, now, warn)
    new = [b for b in soon if warned.get(b['id']) != b['expires']]
    if new:
        alerts.append(ntfy['message'](
            f"{new[0]['name']}'s consent ends on {day(new[0]['expires'])}" if len(new) == 1
            else f"The consent of {len(new)} banks ends soon",
            '\n'.join(f"- {b['name']}: Sure can read it until {day(b['expires'])}" for b in new)
            + '\nRenew it before then: open the accounts page in Sure and press Reconnect. After that day the '
              'bank stops syncing.', 3, group='todo', tags=['hourglass_flowing_sand'], click=click))
    return alerts, {'alerted': sorted(lines), 'warned': {b['id']: b['expires'] for b in soon}}


def state_file():
    folder = Path(os.environ.get('STATE_DIRECTORY') or
                  Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'homeserver-bank-watch')
    folder.mkdir(parents=True, exist_ok=True)
    return folder / 'state.json'


def watch(env):
    path = state_file()
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        state = {}
    alerts, new = watch_banks(read(), state, time.time(), days(env, 'FINANCE_SYNC_MAX_AGE_DAYS', 1),
                              days(env, 'FINANCE_CONSENT_WARN_DAYS', 7), env)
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
    banks, now = read(), time.time()
    if banks is None:
        sys.exit("Sure's database doesn't answer")

    def stamp(seconds, form):
        return time.strftime(form, time.localtime(seconds)) if seconds else 'never'
    for bank in banks:
        print(f"{bank['name']}: synced {stamp(bank['synced'], '%Y-%m-%d %H:%M')}, "
              f"consent until {stamp(bank['expires'], '%Y-%m-%d')}")
    lines = list(stopped(banks, now, days(env, 'FINANCE_SYNC_MAX_AGE_DAYS', 1)).values())
    lines += [f"{b['name']}: its consent ends on {day(b['expires'])}"
              for b in ending(banks, now, days(env, 'FINANCE_CONSENT_WARN_DAYS', 7))]
    sys.exit('\n'.join(lines) or 0)


if __name__ == '__main__':
    main()
