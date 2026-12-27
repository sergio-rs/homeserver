#!/usr/bin/env python3
"""Tell the phone that one of the server's own background services failed (docs/runbook.md, "Phone
alerts and monitoring"): a watcher that crashes would otherwise look like one with nothing to say.

    scripts/service-failed.py homeserver-backup-watch.service

systemd runs it through OnFailure, which scripts/bootstrap-host.sh sets for every homeserver-*
service. It waits RECOVER first, and up to HANG more for a run that is still going: a service that
runs every few minutes and worked again by itself isn't told. One notice a day for each service, to the To do group. It always ends well: with ntfy
down it tries TRIES times and gives up, and the service's next failure asks again.
"""
import os
import runpy
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / 'scripts/ntfy.py'))
RECOVER = 360  # longer than the five minutes between most timers' runs
HANG, LOOK = 600, 5  # LOOK is short, as a timer may start the next run seconds after one fails
DAY = 86400
TRIES, BETWEEN = 3, 60


def state(unit, run=subprocess.run):
    return run(['systemctl', 'show', '-p', 'ActiveState', '--value', unit], capture_output=True,
               text=True).stdout.strip()


def still_failed(unit, state, sleep):
    """Whether the service's last run ended in a failure, or the one after it hasn't ended in HANG."""
    for _ in range(HANG // LOOK):
        now = state(unit)
        if now not in ('activating', 'deactivating'):
            return now == 'failed'
        sleep(LOOK)
    return True


def notice(unit):
    service = unit.removesuffix('.service')
    task = service.removeprefix('homeserver-').replace('-', ' ')
    return ntfy['message'](f'A background task failed: {task}', "The apps aren't affected, but what this task "
                           f'does or watches may not happen until it works again. On the server, `sudo journalctl -u '
                           f'{service} -n 50` says why.', 3, group='todo', tags=['warning'], sequence=f'failed-{service}')


def main(unit, folder, send=ntfy['send'], state=state, sleep=time.sleep, now=time.time):
    told = folder / unit
    if told.exists() and now() - told.stat().st_mtime < DAY:
        return
    sleep(RECOVER)
    if not still_failed(unit, state, sleep):
        print(f'{unit} works again; nothing sent')
        return
    for left in reversed(range(TRIES)):
        try:
            send(notice(unit))
        except (OSError, subprocess.SubprocessError, IndexError) as error:  # ntfy or Docker is down
            print(f"ntfy doesn't answer: {error}")
            if left:
                sleep(BETWEEN)
            continue
        told.touch()
        os.utime(told, (now(), now()))
        return


if __name__ == '__main__':
    main(sys.argv[1], Path(os.environ['STATE_DIRECTORY']))
