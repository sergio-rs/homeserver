#!/usr/bin/python3 -I
"""Thin out a repository that its server can only add to, on the machine that holds it.

scripts/offsite-host.sh setup installs this as /usr/local/sbin/offsite-prune, owned by root, and lets
the user who set the machine up run it with sudo and no password: `offsite-host.sh prune` does. So it
takes nothing but a repository's name, and the repository's password on standard input. What it keeps is
in /etc/rest-server/keep, which only root writes: one line per plan, restic's --keep options after it,
and "*" for the plans without a line:

    *            --keep-within 1y
    plan:manga   --keep-within 30d

Someone who took over the server can add snapshots, empty ones with any date, and could run this too.
--keep-within is the option they can't turn against the real ones: "the last 30" would let a thousand
empty ones push them out, and one a day, week or month lets an empty one dated later take a real one's
place. A snapshot dated in the future would move that time forward: nothing is forgotten then. Snapshots
without a plan's tag stay, and so do those with the tags of two plans.

It stops the service meanwhile, as rest-server counts the space of its limit only when it starts, and
nothing can start a backup then. It does nothing while a backup to any repository here runs, and the
service starts again however this ends.
"""
import datetime
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

DATA = Path("/srv/offsite/restic")
KEEP = Path("/etc/rest-server/keep")
RESTIC = "/usr/local/bin/restic"
LOCK = 1800  # Seconds. A running restic renews its lock every five minutes; an older one is from a dead backup.


def rules(text):
    """{plan's tag or "*": its options} of the keep file."""
    found = {}
    for line in text.splitlines():
        words = line.split("#")[0].split()
        if not words:
            continue
        options = words[1:]
        if not options or len(options) % 2 or not all(re.fullmatch(r"--keep-[a-z-]+", o) for o in options[::2]):
            raise SystemExit(f"{KEEP}: not a rule: {line.strip()}")
        found[words[0]] = options
    if "*" not in found:
        raise SystemExit(f'{KEEP} has no line for "*", the plans without one of their own.')
    return found


def plan(snapshots, keep, now):
    """[(tag, options)], one forget for each plan with snapshots; it stops at one dated in the future."""
    late = [s["short_id"] for s in snapshots if when(s["time"]) > now]
    if late:
        raise SystemExit("Snapshots dated in the future: " + ", ".join(late) + ". Nothing forgotten: look at them first.")
    tags = sorted({tag for s in snapshots for tag in s.get("tags") or [] if re.fullmatch(r"plan:[\w.-]+", tag)})
    if len(tags) > 100:
        raise SystemExit(f"Snapshots of {len(tags)} plans, more than a server has. Nothing forgotten: look at them first.")
    # --keep-tag: no plan's rule takes away a snapshot that is another plan's too.
    return [(tag, keep.get(tag, keep["*"]) + [o for other in tags if other != tag for o in ("--keep-tag", other)])
            for tag in tags]


def when(text):
    """restic writes nanoseconds, which Python's dates don't take."""
    return datetime.datetime.fromisoformat(re.sub(r"\.\d+", "", text))


def busy(data, now):
    """The repositories under data that a restic is using, by the age of their locks."""
    found = set()
    for lock in data.glob("*/locks/*"):
        try:
            if now - lock.stat().st_mtime < LOCK:
                found.add(lock.parent.parent.name)
        except FileNotFoundError:
            pass  # Its backup ended just now.
    return sorted(found)


def stop_if_free(data, run=subprocess.run, now=time.time):
    """Stop the service when no backup runs; it looks again after the stop, as one may have just begun.
    That one goes on: the service is back at once, and restic tries again for minutes."""
    for stop in (True, False):
        if used := busy(data, now()):
            raise SystemExit(f"A backup to {', '.join(used)} is running: try again later.")
        if stop:
            run(["systemctl", "stop", "rest-server"], check=True)


def on_signals(action):
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(number, action)


def ended(number, frame):
    """A signal ends it as an error does, so the service still starts again, and a second one can't stop that."""
    on_signals(signal.SIG_IGN)
    raise SystemExit(f"Stopped by {signal.Signals(number).name}.")


def main():
    if len(sys.argv) != 2 or not re.fullmatch(r"[a-z][a-z0-9_-]*", sys.argv[1]):
        raise SystemExit("offsite-prune REPOSITORY, with its password on standard input")
    repo = DATA / sys.argv[1]
    secret = sys.stdin.readline().rstrip("\n")
    if not secret:
        raise SystemExit("No password given.")
    if not (repo / "config").is_file():
        raise SystemExit(f"No repository at {repo}: is the disk mounted?")
    keep = rules(KEEP.read_text())
    env = {"PATH": "/usr/bin:/bin", "RESTIC_PASSWORD": secret}

    def restic(*args, read=False):
        # As the service's user, so every file stays its own; no cache, so nothing lands on the system disk.
        done = subprocess.run([RESTIC, "--repo", str(repo), "--no-cache", *args], env=env, text=True, cwd="/",
                              user="rest-server", group="rest-server", extra_groups=[], umask=0o077,
                              stdout=subprocess.PIPE if read else None)
        if done.returncode:
            raise SystemExit(f"restic {args[0]} failed (see above); nothing more was done.")
        return done.stdout

    on_signals(ended)
    try:
        try:
            stop_if_free(DATA)
            restic("unlock")  # Only those a dead backup left behind.
            for tag, options in plan(json.loads(restic("snapshots", "--json", read=True)),
                                     keep, datetime.datetime.now(datetime.timezone.utc)):
                restic("forget", "--quiet", "--tag", tag, "--group-by", "host,tags", *options)
            restic("prune", "--max-unused", "5%")
            restic("check", "--read-data-subset", "5%")
        finally:
            on_signals(signal.SIG_IGN)  # Its own finally: a signal that comes right here still reaches the start.
    finally:
        subprocess.run(["systemctl", "start", "rest-server"], check=True)
    used = sum(f.stat().st_size for f in repo.rglob("*") if f.is_file())
    disk = os.statvfs(repo)
    print(f"The repository takes {used / 2**30:.0f} GiB; {disk.f_bavail * disk.f_frsize / 2**30:.0f} GiB free on the disk.")


if __name__ == "__main__":
    main()
