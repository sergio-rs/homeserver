#!/usr/bin/env python3
"""Reconnect the services that read the debrid mount when it dies under them, and tell the phone.

    scripts/mount-watch.py [--dry-run]

When Decypharr restarts, its FUSE mount at /srv/debrid comes back, but every container that reads
it (Jellyfin, Sonarr, Radarr, Bazarr…) keeps the dead one: "Socket not connected", and nothing on
debrid plays until they're restarted, which nobody notices until a play fails. Every two minutes this lists
/srv/debrid/__all__ inside each container that mounts it:

- Decypharr's FUSE mount is dead on the host (it was killed for going over its memory limit, say):
  Docker can't start it again past that ("transport endpoint is not connected"), and one Docker
  restarted anyway runs without a mount. Either way this stops Decypharr, unmounts it and starts it,
  once per ten minutes, and tells the phone.
- Decypharr itself can't (stopped, or its mount is down): one alert, no restarts, as restarting
  the others wouldn't help.
- A reader can't while Decypharr can: that reader is restarted, and the phone is told which. So is
  one left stopped because Docker couldn't restart it over the dead mount (arr-recovery, say,
  out of memory while the mount is down, stays stopped and Sonarr loses its download client).
- Still dead ten minutes after its restart: one alert for a person, no more restarts until it reads.
- The mount lists its files but none opens (saving Decypharr's settings restarts it inside
  its container, and its cache can come back broken: "Input/output error" on every file,
  while every listing above looks fine): a few KB of three videos are read on the host, and when
  none of them opens, Decypharr is restarted the same way. Still the same after that: one alert for
  a person (an expired debrid subscription looks like this too), no more restarts until one opens.
  The videos are read from TorBox's and Real-Debrid's folders apart: a broken cache fails both, while
  one debrid down fails only its own (when TorBox's API stops answering, its share of the
  library doesn't play). Only one failing, or every failing one's service not answering: one alert
  saying which debrid, no restart, as restarting Decypharr wouldn't bring it back. TorBox's API is
  asked through WARP, the way Decypharr reaches it, and directly when that fails, to tell an outage
  at TorBox from WARP not getting through.
- Some library titles don't open while the rest do and every debrid answers (as many as one in fifteen
  of a debrid's files). Decypharr checks a debrid link once
  and remembers a failed check (a passing error at TorBox, its API unreachable for a while) until it restarts: the
  file fails at once, with nothing in its log. A few random library files are read every run; one
  that fails that way is read every run after, and once it has failed for ten minutes Decypharr is
  restarted while nobody is watching: at most every hour for a download waiting to import, every
  six hours for a library file, as one read in a few hundred fails like this and a library file
  only matters to whoever plays it (an hourly limit for those meant ten restarts in a day). Just before,
  why each one fails goes to this unit's journal ("stuck: ..."), as the restart wipes it. A file that
  still fails after that is really gone (the repair sweep's job): it's left out from then on, and
  the phone is told once. So is any other file of that torrent that fails for ten minutes within
  a day, with no restart for it (a pack half gone from its debrid would take one restart per file otherwise).
- Decypharr crashed but Docker still shows it Up (reading a link to a pack gone from its
  debrid panics it, its main process is a zombie and a thread hangs on its own mount, so every read
  of the mount hangs too): it counts as a dead mount, and the FUSE connection is aborted so that it
  can stop and start at all. Only once Docker says it has stopped is it unmounted. Won't stop, or
  won't start: an urgent alert, nothing unmounted. A file read here that brings it down is left out:
  a download's links are removed, as arr-recovery searches again, and a library title is reported.
  Three restarts for a dead mount in half an hour: one alert for a person.
- A debrid refuses its key, or Decypharr can't sync with it (once a key is regenerated
  every file of that debrid hangs, while the keyless API checks above say it answers).
  Every run asks each debrid's account with the key in .env: refused (TorBox's AUTH_ERROR,
  Real-Debrid's 401/403), one urgent alert with where to copy a new key, and no restart for stuck
  files meanwhile. One alert when Decypharr's config holds another key than .env (compared here,
  never printed), and one when its last three list refreshes logged "Failed to get remote".
  Subscriptions ending are arr-recovery's (services/arr-recovery/debrid.py).

A slow answer (timeout) is a busy debrid, not a dead mount: left alone. State in $STATE_DIRECTORY;
run by the timer that scripts/bootstrap-host.sh installs. The same run watches every container for
running out of memory or hanging, and those restarted nightly (scripts/container_watch.py).
"""
import argparse
import calendar
import errno
import json
import os
import random
import re
import runpy
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
containers = runpy.run_path(str(ROOT / "scripts/container_watch.py"))
choices = runpy.run_path(str(ROOT / "scripts/jellyfin_choices.py"))
language = runpy.run_path(str(ROOT / "scripts/language.py"))["language"]
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
kuma_push = runpy.run_path(str(ROOT / "scripts/kuma_push.py"))["push"]
message, label, names, duration = ntfy["message"], ntfy["name"], ntfy["names"], ntfy["duration"]

# Where this server keeps them (.env): /srv unless init was given another data folder.
MOUNT = (ntfy["load_env"]().get("DEBRID_MOUNT") or "/srv/debrid").rstrip("/")
LIBRARY = (ntfy["load_env"]().get("LIBRARY_DIR") or "/srv/library").rstrip("/")
LIBRARY_FOLDERS = ("series", "movies", "anime")
DOWNLOADS = LIBRARY + "/downloads"
SOURCE = "decypharr"
RESTART = "decypharr-restart"  # One log message per restart: the readers' reconnect replaces it.
RETRY = 600  # A reader restarted this recently and still dead needs a person, not another restart.
DEAD = ("not connected", "No such device")  # ENOTCONN ("Socket"/"Transport endpoint"), ENODEV
VIDEO = (".mkv", ".mp4", ".avi", ".m4v", ".ts")
SAMPLES = 3     # Videos read per run, from torrents spread across the mount: one gone is just that one.
SETTLE = 300    # Decypharr just started: its cache is still filling, failed reads mean nothing yet.
SPOT = 4        # Random library files read per run for links Decypharr gave up on.
# Restarts of Decypharr for those, at most this often, and only with nobody watching.
STUCK_EVERY = 3600
LIBRARY_STUCK_EVERY = 6 * 3600  # When only library files fail: nothing waits on them.
RECHECK = 600   # A file has to go on failing this long, as a passing failure needs no restart.
# Downloads waiting to import, read too: a season pack is dozens of new links checked at once, and one
# failed check holds that file, and every import queued behind its pack, until a restart.
# Not the newest ones, still settling, nor old ones: the midnight clear has seen those.
DOWNLOAD_AGE = (300, 6 * 3600)
DEAD_FOR = 30 * 86400   # A file still failing after one is ignored this long.
# A torrent with a file that a restart didn't bring back has lost its debrid copy, not a link check:
# its other failing files are counted dead too, for this long after (otherwise a pack
# half gone from its debrid takes an hourly restart per file the spot check happens to read).
SPENT_FOR = 86400
# Decypharr's folder per debrid, and a request that tells whether the service answers at all.
PROVIDERS = {"TorBox": "https://api.torbox.app/v1/api/stats",
             "Real-Debrid": "https://api.real-debrid.com/rest/1.0/time"}
# Those Decypharr reaches through the warp container (their addresses aren't always reachable directly; see set_debrids in arr-init).
THROUGH_WARP = {"TorBox"}
WARP = "warp"
CONNECTIONS = "/sys/fs/fuse/connections"
CRASH_WINDOW = 1800  # This many restarts for a dead mount within it want a person (CRASHES).
CRASHES = 3
# Each debrid's account, asked with the key in .env: the API above answers any key (with a regenerated key
# every call of Decypharr's is refused, and this watch would restart it
# for "links it gave up on" while the debrid "answers"). (variable, Decypharr's provider, URL, where
# a person copies the key, debrid-key.sh's argument, make's target)
ACCOUNTS = {"TorBox": ("TORBOX_API_KEY", "torbox", "https://api.torbox.app/v1/api/user/me", "torbox.app/settings",
                       "scripts/debrid-key.sh torbox"),
            "Real-Debrid": ("REAL_DEBRID_API_KEY", "realdebrid", "https://api.real-debrid.com/rest/1.0/user",
                            "real-debrid.com/apitoken", "scripts/debrid-key.sh")}
PROXY = "http://{}:1080"  # debrid-proxy, as Decypharr asks TorBox: through WARP, directly when WARP fails.
EXPLAIN_FOR = 60  # Seconds a restart waits, at most, to note why the files behind it don't open.
SYNC_FAILS = 3  # Decypharr's list refreshes failing in a row ("Failed to get remote") that want a person.


def unwaited(command, capture_output=True, timeout=60):
    """subprocess.run that gives up on a read: killed on a hung mount it stays in the kernel, and
    run() would wait for it, holding back the very run that heals the mount."""
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        raise
    return subprocess.CompletedProcess(command, process.returncode, out, err)


def probe(name, run=subprocess.run, timeout=30):
    """"ok", "dead" (the mount is gone in that container) or "slow" (no answer, or not running)."""
    try:
        result = run(["docker", "exec", name, "ls", MOUNT + "/__all__"], capture_output=True, text=True,
                     timeout=timeout)
    except subprocess.TimeoutExpired:
        return "slow"
    if result.returncode == 0:
        return "ok"
    return "dead" if any(d in result.stderr for d in DEAD) else "slow"


def readers(run=subprocess.run):
    """Running containers with the debrid mount, Decypharr first."""
    names = run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True,
                check=True).stdout.split()
    if not names:
        return []
    found = [c["Name"].lstrip("/") for c in json.loads(run(["docker", "inspect", *names], capture_output=True,
                                                           text=True, check=True).stdout)
             if any(m.get("Destination") == MOUNT for m in c.get("Mounts") or [])]
    return sorted(found, key=lambda n: n != SOURCE)


def stranded(run=subprocess.run):
    """Stopped containers with the debrid mount that Docker couldn't start again over a dead one
    ("invalid mount config ... transport endpoint is not connected"). One stopped by hand has no such
    error and stays stopped."""
    names = run(["docker", "ps", "-a", "--filter", "status=exited", "--format", "{{.Names}}"],
                capture_output=True, text=True, check=True).stdout.split()
    if not names:
        return []
    return sorted(c["Name"].lstrip("/") for c in json.loads(run(["docker", "inspect", *names], capture_output=True,
                                                                text=True, check=True).stdout)
                  if c["Name"].lstrip("/") != SOURCE
                  and any(m.get("Destination") == MOUNT for m in c.get("Mounts") or [])
                  and any(d in (c.get("State") or {}).get("Error", "") for d in DEAD))


def crashed(run=subprocess.run, read=lambda path: Path(path).read_text()):
    """True when Decypharr's main process is a zombie: Docker says Up and every read of its mount
    hangs on a thread waiting for itself."""
    try:
        pid = run(["docker", "inspect", "-f", "{{.State.Pid}}", SOURCE], capture_output=True, text=True,
                  timeout=30).stdout.strip()
        return read(f"/proc/{pid}/stat").rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError, subprocess.SubprocessError):
        return False


def stale_source(run=subprocess.run, stat=os.stat, zombie=crashed):
    """True when Decypharr's mount is dead on the host: stopped, it can't be started over it; running
    (restarted by Docker after a kill), it couldn't mount and serves nothing; crashed, it hangs."""
    result = run(["docker", "inspect", "-f", "{{.State.Status}}", SOURCE], capture_output=True, text=True)
    if result.stdout.strip() not in ("exited", "created", "dead", "running"):
        return False  # restarting, or not there at all
    if result.stdout.strip() == "running" and zombie():
        return True  # Asked first: this stat could hang.
    try:
        stat(MOUNT)
    except OSError as error:
        return error.errno in (errno.ENOTCONN, errno.ENODEV)
    return False


def fuse_connection(read=lambda: Path("/proc/self/mountinfo").read_text()):
    """The mount's number under /sys/fs/fuse/connections, None when it isn't mounted."""
    found = None
    for fields in map(str.split, read().splitlines()):
        if len(fields) > 4 and fields[4] == MOUNT and "-" in fields and fields[fields.index("-") + 1].startswith("fuse"):
            found = fields[2].split(":")[1]
    return found


def abort_connection(number):
    """Fail every request waiting on the mount, the thread of Decypharr's that hangs on it included."""
    try:
        Path(f"{CONNECTIONS}/{number}/abort").write_text("1")
    except OSError as error:
        print(f"FUSE connection {number} not aborted ({error})")


def restart_source(run=subprocess.run, connection=fuse_connection, abort=abort_connection, sleep=time.sleep):
    """Stop Decypharr, unmount it and start it on a clean mount; True when it's running again.

    Unmounted only once Docker says it has stopped: when `docker stop` fails ("is zombie and can
    not be killed"), unmounting anyway takes the mount from a Decypharr still running. A crashed one
    won't stop until the connection is aborted, and its thread on the mount holds up `docker start`
    even after a stop that worked, so that's aborted either way."""
    def status():
        try:
            return run(["docker", "inspect", "-f", "{{.State.Status}}", SOURCE], capture_output=True, text=True,
                       timeout=30).stdout.strip()
        except subprocess.SubprocessError:
            return ""

    def stop():
        try:
            run(["docker", "stop", SOURCE], capture_output=True, timeout=120)
        except subprocess.SubprocessError:
            pass
        return status() == "exited"

    number = connection()
    if not stop():
        if number:
            abort(number)
        sleep(5)
        if not stop():
            print(f"{SOURCE} didn't stop; left mounted")
            return False
    if number:
        abort(number)
    try:
        run(["fusermount3", "-uz", MOUNT], capture_output=True, timeout=60)
        run(["docker", "start", SOURCE], capture_output=True, timeout=300)
    except subprocess.SubprocessError as error:
        print(f"{SOURCE} didn't start ({error})")
        return False
    return status() == "running"


def drop_links(path, walk=os.walk, islink=os.path.islink, unlink=os.unlink, rmdir=os.rmdir):
    """Remove the links of the download holding this file. Links only: the files are on the debrid."""
    parts = Path(path).relative_to(DOWNLOADS).parts
    if len(parts) < 3:
        unlink(path)
        return
    folder = f"{DOWNLOADS}/{parts[0]}/{parts[1]}"
    for root, dirs, files in walk(folder, topdown=False):
        for name in files:
            if islink(f"{root}/{name}"):
                unlink(f"{root}/{name}")
        try:
            rmdir(root)
        except OSError:
            pass  # Something that isn't a link is in there.


def killer_plan(killers, dead, now, drop=drop_links):
    """(alerts, new dead files) for files that brought Decypharr down when read. Downloads go, as
    arr-recovery searches again; a library title stays for a person and isn't read again."""
    alerts, dead = [], dict(dead)
    for path in killers:
        dead[path] = now
        if path.startswith(DOWNLOADS + "/"):
            drop(path)
            alerts.append(message(
                "Removed a download that crashed Decypharr", f"Reading {Path(path).stem} brought Decypharr down, so its "
                "links are gone from the downloads folder. Nothing to do; the show is searched again.", 3,
                group="log", tags=["electric_plug"]))
        else:
            alerts.append(message(
                "A library title crashes Decypharr", f"Reading {Path(path).stem} brought Decypharr down, and anyone who "
                "plays it will too. Its debrid copy is probably gone: delete the file in Sonarr or Radarr and search "
                "again.", 4, tags=["electric_plug"]))
    return alerts, dead


def crash_plan(crashes, now):
    """(alerts, new restart times) for one more restart for a dead mount."""
    crashes = [at for at in crashes if now - at < CRASH_WINDOW] + [now]
    if len(crashes) != CRASHES:
        return [], crashes
    return [message(
        "Decypharr keeps crashing", f"Restarted {CRASHES} times in half an hour, so debrid titles keep stopping. "
        "Something keeps reading a link it can't handle: docker logs decypharr, look for panic; "
        "ps -ef | grep /srv/ while it runs shows what reads what. Links to a deleted pack are the usual reason.",
        4, tags=["electric_plug"], sequence="debrid-crashes")], crashes


def samples(listdir=os.listdir, count=SAMPLES, root=MOUNT + "/__all__"):
    """A video from each of a few torrents spread across a folder of the mount, the same ones while
    they last."""
    try:
        torrents = sorted(listdir(root))
    except OSError:
        return []
    found = []
    for name in torrents[::max(1, len(torrents) // count)]:
        stack = [(f"{root}/{name}", 0)]
        while stack:
            path, depth = stack.pop()
            try:
                children = listdir(path)  # a torrent's folder can be named like its video
            except NotADirectoryError:
                if path.lower().endswith(VIDEO):
                    found.append(path)
                    break
                continue
            except OSError:
                continue
            if depth < 2:
                stack.extend((f"{path}/{child}", depth + 1) for child in sorted(children, reverse=True))
        if len(found) == count:
            break
    return found


def content(files, run=unwaited):
    """"ok" when one of the videos opens, "broken" when none does ("Input/output error", as when
    Decypharr's cache breaks), else "unknown" (too few to tell, or a slow debrid: left alone)."""
    if len(files) < 2:
        return "unknown"
    for path in files:
        try:
            result = run(["head", "-c", "65536", path], capture_output=True, timeout=60)
        except subprocess.TimeoutExpired:
            return "unknown"
        if result.returncode == 0 and result.stdout:
            return "ok"
        if b"Input/output error" not in result.stderr:
            return "unknown"
    return "broken"


def answers(url, opener=urllib.request.urlopen):
    """Whether a debrid's API answers at all: an outage on their side times out or gives a 5xx."""
    try:
        with opener(urllib.request.Request(url, headers={"User-Agent": "homeserver-mount-watch"}), timeout=15):
            return True
    except urllib.error.HTTPError as error:
        return error.code < 500
    except (OSError, ValueError):
        return False


def library_files(root=LIBRARY, walk=os.walk, readlink=os.readlink):
    """The library's links into the debrid mount."""
    found = []
    for folder in LIBRARY_FOLDERS:
        for path, _dirs, files in walk(f"{root}/{folder}"):
            for name in files:
                try:
                    if readlink(f"{path}/{name}").startswith(MOUNT + "/"):
                        found.append(f"{path}/{name}")
                except OSError:
                    continue
    return found


def waiting_downloads(now, root=DOWNLOADS, walk=os.walk, readlink=os.readlink, lstat=os.lstat, age=DOWNLOAD_AGE):
    """Links into the debrid mount that Sonarr or Radarr haven't imported yet; importing moves them."""
    found = []
    for path, _dirs, files in walk(root):
        for name in files:
            try:
                if (name.lower().endswith(VIDEO) and readlink(f"{path}/{name}").startswith(MOUNT + "/")
                        and age[0] <= now - lstat(f"{path}/{name}").st_mtime <= age[1]):
                    found.append(f"{path}/{name}")
            except OSError:
                continue
    return found


def spot_check(files, run=unwaited, zombie=lambda: False, killers=None):
    """(opened, failed): the files read, and those refused with "Input/output error". A slow read is
    neither. A read that leaves Decypharr crashed goes in killers instead, and is the last."""
    opened, failed = [], []
    for path in files:
        try:
            result = run(["head", "-c", "65536", path], capture_output=True, timeout=60)
        except subprocess.TimeoutExpired:
            result = None
        if result and result.returncode == 0 and result.stdout:
            opened.append(path)
            continue
        if zombie():
            if killers is not None:
                killers.append(path)
            break
        if result and b"Input/output error" in result.stderr:
            failed.append(path)
    return opened, failed


def playing(env=None, run=subprocess.run, opener=urllib.request.urlopen):
    """Whether anyone is watching something on Jellyfin; True when it can't be told."""
    env = env if env is not None else ntfy["load_env"]()
    try:
        ip = run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", "jellyfin"],
                 capture_output=True, text=True, timeout=30).stdout.split()[0]
        request = urllib.request.Request(f"http://{ip}:8096/Sessions", headers={
            "Authorization": f'MediaBrowser Token="{env["JELLYFIN_API_KEY"]}"'})
        with opener(request, timeout=15) as response:
            return any(session.get("NowPlayingItem") for session in json.load(response))
    except (OSError, IndexError, KeyError, ValueError, subprocess.SubprocessError):
        return True


def jellyfin_db(env=None):
    env = env if env is not None else ntfy["load_env"]()
    return Path(env.get("APPDATA_DIR") or "/srv/appdata") / "jellyfin/config/data/jellyfin.db"


def mark_variants(db, env, mark=choices["mark"]):
    """A file with both Spanishes starts in the household's: see mark() in scripts/jellyfin_choices.py.
    False when the database couldn't be written: fix_choices() waits then, or it could move a pick to a
    track not marked yet, and it moves each pick once."""
    if not Path(db).exists():
        return True
    try:
        if marked := mark(db, language(env)):
            print(f"jellyfin: {marked} audio tracks marked as the other variant of the language")
    except (OSError, choices["sqlite3"].Error) as error:
        print(f"jellyfin: audio variants not marked ({error})")
        return False
    return True


def fix_choices(db, done, noted, now, watching=playing, run=subprocess.run, find=None, write=None, read=None,
                hour=lambda now: time.localtime(now).tm_hour):
    """(alerts, rows done, notes) for scripts/jellyfin_choices.py, in the nightly hour: the stale
    picks are fixed with Jellyfin stopped (nobody watching), then every pick's languages noted for
    the next swap. Rows it wrote are remembered (done) until they stop looking stale."""
    find, write, read = find or choices["stale"], write or choices["write"], read or choices["notes"]
    if hour(now) != containers["NIGHTLY_HOUR"] or not Path(db).exists():
        return [], done, noted
    alerts = []
    try:
        fixes = find(db, noted)
    except (OSError, choices["sqlite3"].Error) as error:
        print(f"jellyfin choices skipped ({error})")
        return [], done, noted
    keys = {choices["key"](fix) for fix in fixes}
    done = [k for k in done if k in keys]
    fixes = [fix for fix in fixes if choices["key"](fix) not in done]
    if fixes and not watching():
        def status():
            try:
                return run(["docker", "inspect", "-f", "{{.State.Status}}", "jellyfin"], capture_output=True,
                           text=True, timeout=30).stdout.strip()
            except subprocess.SubprocessError:
                return ""
        try:
            run(["docker", "stop", "jellyfin"], capture_output=True, timeout=120)
        except subprocess.SubprocessError:
            pass
        if status() == "exited":
            try:
                print(f"jellyfin choices: {write(db, fixes)} picks moved to the new files' tracks or forgotten")
                done = done + [choices["key"](fix) for fix in fixes]
            except (OSError, choices["sqlite3"].Error) as error:
                print(f"jellyfin choices not written ({error})")
        try:
            run(["docker", "start", "jellyfin"], capture_output=True, timeout=120)
        except subprocess.SubprocessError:
            pass
        if status() != "running":
            alerts.append(message("Jellyfin didn't start again", "It was stopped at night to fix the audio and "
                                  "subtitle picks of swapped files and didn't come back, so nothing plays. Run: "
                                  "docker start jellyfin", 5, tags=["warning"], sequence="jellyfin-choices"))
    try:
        noted = {**noted, **read(db)}
    except (OSError, choices["sqlite3"].Error) as error:
        print(f"jellyfin choices: languages not noted ({error})")
    return alerts, done, noted


def torrent_of(path, readlink=os.readlink):
    """The torrent folder in the mount that a library link points into (the link alone, never the mount)."""
    try:
        return str(Path(readlink(path)).parent)
    except OSError:
        return path


def stuck_plan(opened, failed, state, now, started=0, up=lambda: True, watching=lambda: True, torrent=torrent_of):
    """(restart Decypharr?, alerts, new state) from a spot check of library files. A file that fails
    goes in suspects, read again every run, and counts once it has failed for RECHECK; stuckCleared
    counts those that opened again by themselves. up() and watching() are only asked when a restart
    is otherwise due. A file that has failed for RECHECK in a torrent with a file a restart didn't bring
    back (SPENT_FOR) is dead at once: one more restart wouldn't bring it back either."""
    healed = state.get("stuckHealed") or 0
    dead = {path: at for path, at in (state.get("deadFiles") or {}).items() if now - at < DEAD_FOR}
    tried = state.get("stuckFiles") or []
    suspects = state.get("suspects") or {}
    alerts = []
    if now - started >= SETTLE:
        gone = [path for path in failed if path in tried and path not in dead]
        for path in gone:
            dead[path] = now
        spent = {torrent(path) for path, at in dead.items() if now - at < SPENT_FOR}
        along = [path for path in failed if path not in dead and now - suspects.get(path, now) >= RECHECK
                 and torrent(path) in spent]
        for path in along:
            dead[path] = now
        titles = [path for path in gone + along if not path.startswith(DOWNLOADS + "/")]  # arr-recovery replaces downloads.
        if titles:
            alerts.append(message(
                "Library titles that don't open", f"{', '.join(Path(p).stem for p in titles)} still won't open after "
                "a Decypharr restart, for it or for others from the same torrent: its debrid copy is gone. "
                "Decypharr's repair sweep adds it back or has Sonarr/Radarr search again; if it still doesn't "
                "play in a day, search it by hand.", 3, group="log", tags=["electric_plug"]))
    cleared = (state.get("stuckCleared") or 0) + sum(path in opened for path in suspects)
    failing = {path: suspects.get(path, now) for path in failed if path not in dead}
    if now - started < SETTLE:  # These reads mean nothing yet, either way.
        failing = {path: at for path, at in suspects.items() if path not in opened}
    state = {"stuckHealed": healed, "stuckFiles": tried, "deadFiles": dead, "suspects": failing,
             "stuckCleared": cleared}
    candidates = [path for path, at in failing.items() if now - at >= RECHECK]
    waits = any(path.startswith(DOWNLOADS + "/") for path in candidates)
    if (not candidates or not opened or now - started < SETTLE
            or now - healed < (STUCK_EVERY if waits else LIBRARY_STUCK_EVERY)
            or not up() or watching()):
        return False, alerts, state
    state.update(stuckHealed=now, stuckFiles=candidates, suspects={})
    return True, alerts + [message(
        "Restarted Decypharr", f"Some library titles had stopped opening ({', '.join(Path(p).stem for p in candidates)}"
        ", for one) though the rest played and the debrids answered: Decypharr keeps a failed link check until it "
        "restarts. Restarted it while nobody was watching; they play again in a minute or two. Nothing to do.", 2,
        group="log", tags=["electric_plug"], sequence=RESTART)], state


def answers_through_warp(url, run=subprocess.run):
    """answers(), asked from inside the warp container, through its tunnel."""
    try:
        code = run(["docker", "exec", WARP, "curl", "-s", "-o", "/dev/null", "-m", "15", "-w", "%{http_code}",
                    "-A", "homeserver-mount-watch", url], capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False
    return code.isdigit() and 0 < int(code) < 500


def service_up(name, direct=answers, through_warp=answers_through_warp):
    """True when a debrid's API answers the way Decypharr asks it, else why not, for the alert."""
    url = PROVIDERS[name]
    if name not in THROUGH_WARP:
        return direct(url) or f"{name} isn't answering (an outage on their side, most likely)"
    if through_warp(url):
        return True
    if direct(url):
        return (f"{name} answers, but not through WARP: Decypharr reaches it directly meanwhile, which "
                "fails whenever its Cloudflare address is unreachable (docker logs warp; docker restart warp may bring it back)")
    return f"{name} isn't answering, directly or through WARP (an outage on their side, most likely)"


def content_plan(found, state, now, started=0, up=None):
    """(restart Decypharr?, alerts, new state) from content()'s answer per debrid ({"TorBox": "ok",
    ...}) and whether each failing one's service answers (up: True, or why not). Decypharr's cache broken fails every
    debrid while they answer: one restart, then one alert and no more restarts until a video opens.
    Only some failing, or the failing ones not answering: one alert per debrid, no restart."""
    up = up or {}
    if isinstance(found, str):
        found = {"": found}
    alerted = dict(state.get("providerAlerted") or {})
    state = {k: state.get(k) for k in ("contentHealed", "contentAlerted")}
    alerts = [message(f"{name} plays again", f"Titles on {name} open again.", 2, tags=["white_check_mark"],
                      sequence=f"debrid-{name}") for name in sorted(alerted) if found.get(name) == "ok"]
    alerted = {name: at for name, at in alerted.items() if found.get(name) != "ok"}
    broken = sorted(name for name, answer in found.items() if answer == "broken")
    if not broken and any(answer == "ok" for answer in found.values()):
        if state["contentAlerted"]:
            alerts.append(message("Debrid plays again", "Decypharr's files open again.", 2,
                                  tags=["white_check_mark"], sequence="debrid-content"))
        return False, alerts, {"contentHealed": None, "contentAlerted": None, "providerAlerted": alerted}
    state["providerAlerted"] = alerted
    if not broken or now - started < SETTLE:
        return False, alerts, state
    if any(answer == "ok" for answer in found.values()) or not any(up.get(name, True) is True for name in broken):
        for name in broken:
            if name in alerted:
                continue
            alerted[name] = now
            why = up.get(name, True)
            reason = (f"{why}, so titles stored there don't play" if why is not True else
                      f"{name}'s files give \"Input/output error\" though it answers, so titles stored there don't "
                      "play; check its subscription and docker logs decypharr")
            others = [n for n, answer in found.items() if answer == "ok"]
            alerts.append(message(
                f"{name} titles don't play", f"{reason}." + (f" {' and '.join(others)} ones do." if others else "")
                + " Restarting Decypharr wouldn't help, so it's left alone; a message follows when they play again.",
                4, tags=["electric_plug"], sequence=f"debrid-{name}"))
        return False, alerts, state
    if not state["contentHealed"]:
        state["contentHealed"] = now
        return True, [message(
            "Restarted Decypharr", "Its files had stopped opening (\"Input/output error\"), though the mount still "
            "listed them, so nothing on debrid played. Restarted it on a clean mount; debrid titles play again in a "
            "minute or two. Nothing to do.", 3, group="log", tags=["electric_plug"], sequence=RESTART)], state
    if not state["contentAlerted"]:
        state["contentAlerted"] = now
        return False, [message(
            "Nothing on debrid plays", "Decypharr's files still don't open after restarting it, so nearly the whole "
            "library is unplayable. Check that the TorBox and Real-Debrid subscriptions are active, and "
            "docker logs decypharr.", 5, tags=["electric_plug"], sequence="debrid-content")], state
    return False, [], state


def source_started(run=subprocess.run):
    """When Decypharr last started (0 when it can't be told)."""
    out = run(["docker", "inspect", "-f", "{{.State.StartedAt}}", SOURCE], capture_output=True, text=True).stdout
    try:
        return calendar.timegm(time.strptime(out.strip()[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def plan(status, state, now, started=0):
    """(containers to restart, alerts as ntfy message()s, new state) from each one's status.

    started: when Decypharr last started. A reader restarted before that was restarted for an older
    mount: dead again, it's restarted again rather than counted as a restart that didn't help."""
    state = {"restarted": dict(state.get("restarted", {})), "alerted": list(state.get("alerted", [])),
             "sourceDown": state.get("sourceDown"), "deadSince": dict(state.get("deadSince", {}))}
    for name, when in list(state["restarted"].items()):
        if when < started:
            del state["restarted"][name]
            if name in state["alerted"]:
                state["alerted"].remove(name)
    alerts, restart = [], []
    if status.get(SOURCE) != "ok":
        if status.get(SOURCE) == "dead" or SOURCE not in status:
            if not state["sourceDown"]:
                state["sourceDown"] = now
                alerts.append(message(
                    "Nothing on debrid plays", "Decypharr isn't serving the debrid mount, so nearly the whole library "
                    "is unplayable. It usually comes back by itself in a few minutes.\nIf it doesn't: "
                    "fusermount3 -uz /srv/debrid, then docker compose start decypharr.",
                    5, tags=["electric_plug"], sequence="debrid-mount"))
        return restart, alerts, state  # slow: Decypharr busy, the readers' answers mean nothing now
    if state["sourceDown"]:
        alerts.append(message("Debrid plays again", f"Decypharr's mount is back, after "
                              f"{duration(now - state['sourceDown'])}.", 2, tags=["white_check_mark"],
                              sequence="debrid-mount"))
        state["sourceDown"] = None
    for name, s in status.items():
        if name == SOURCE:
            continue
        if s == "ok":
            state["restarted"].pop(name, None)
            since = state["deadSince"].pop(name, None)
            if name in state["alerted"]:
                state["alerted"].remove(name)
                alerts.append(message(f"{label(name)} reads debrid again",
                                      f"After {duration(now - (since or now))}.", 2, tags=["white_check_mark"],
                                      sequence=f"mount-{name}"))
        elif s == "dead":
            state["deadSince"].setdefault(name, now)
            if now - state["restarted"].get(name, 0) >= RETRY and name not in state["alerted"]:
                if name in state["restarted"]:  # restarted once already and still dead
                    state["alerted"].append(name)
                    alerts.append(message(
                        f"{label(name)} can't read debrid", "It still sees a dead mount (\"Socket not connected\") "
                        "after being restarted, so what it serves from debrid doesn't work. Check it: "
                        f"docker logs {name}.", 4, tags=["electric_plug"], sequence=f"mount-{name}"))
                else:
                    restart.append(name)
                    state["restarted"][name] = now
    if restart:
        alerts.append(message(
            "Reconnected the debrid mount", f"Decypharr had restarted and {names(restart)} kept its old mount, so "
            "debrid titles didn't play there for a few minutes. Restarted them; nothing to do.", 2,
            group="log", tags=["electric_plug"], sequence=RESTART))
    return restart, alerts, state


def key_rejected(name, key, opener=None):
    """True when the debrid refuses the key (TorBox: AUTH_ERROR, Real-Debrid: 401 or 403), False when
    it takes it, None when it can't be told (no answer, or a 403 that isn't TorBox's, from Cloudflare)."""
    if opener is None:
        proxies = {}
        if name in THROUGH_WARP:
            try:
                proxies = {"https": PROXY.format(ntfy["container_ip"]("debrid-proxy"))}
            except (IndexError, subprocess.SubprocessError):
                return None
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies)).open
    request = urllib.request.Request(ACCOUNTS[name][2], headers={
        "Authorization": f"Bearer {key}", "User-Agent": "homeserver-mount-watch"})
    try:
        with opener(request, timeout=20):
            return False
    except urllib.error.HTTPError as error:
        if name != "TorBox":
            return True if error.code in (401, 403) else None
        try:
            return json.load(error).get("error") in ("AUTH_ERROR", "BAD_TOKEN", "NO_AUTH") or None
        except (OSError, ValueError, AttributeError):
            return None
    except (OSError, ValueError):
        return None


def decypharr_config(env=None):
    """Decypharr's config.json, {} when it can't be read."""
    env = env if env is not None else ntfy["load_env"]()
    try:
        return json.loads((Path(env.get("APPDATA_DIR") or "/srv/appdata") / "decypharr/config.json").read_text())
    except (OSError, ValueError):
        return {}


def keys_match(env, config):
    """{debrid: whether every key Decypharr has for it is the one in .env}, for each debrid with a key in .env."""
    found = {}
    for name, (var, provider, *_rest) in ACCOUNTS.items():
        if not env.get(var):
            continue
        keys = [k for d in config.get("debrids") or [] if d.get("provider") == provider
                for k in [d.get("api_key"), *(d.get("download_api_keys") or [])]]
        found[name] = bool(keys) and all(k == env[var] for k in keys)
    return found


def key_plan(rejected, matching, state):
    """(alerts, new state) from key_rejected() and keys_match() per debrid: one alert when a debrid
    refuses the key in .env, one when Decypharr's isn't it, and one each when that's fixed."""
    was = state.get("keys") or {}
    keys = {"rejected": sorted(n for n in ACCOUNTS if rejected.get(n) or (rejected.get(n) is None and n in
                                                                          (was.get("rejected") or []))),
            "mismatch": sorted(n for n, same in matching.items() if not same)}
    alerts = []
    for name in ACCOUNTS:
        _var, _provider, _url, page, command = ACCOUNTS[name]
        fix = f"Copy the key from {page} and run {command}, then make up and make arr-init."
        if name in keys["rejected"] and name not in (was.get("rejected") or []):
            alerts.append(message(
                f"{name} refuses its key", f"{name} rejects the API key in .env, so nothing new on {name} plays and "
                f"Decypharr can't renew its links (it was probably regenerated). {fix}", 5, tags=["key"],
                sequence=f"debrid-key-{name}"))
        elif name in (was.get("rejected") or []) and rejected.get(name) is False:
            alerts.append(message(f"{name} takes its key again", "Its API accepts the key in .env.", 2,
                                  tags=["white_check_mark"], sequence=f"debrid-key-{name}"))
        if name in keys["mismatch"] and name not in (was.get("mismatch") or []):
            alerts.append(message(
                f"Decypharr's {name} key isn't the one in .env", f"Decypharr's config holds a different {name} key "
                f"from .env, so one of them is out of date. {fix}", 4, tags=["key"],
                sequence=f"decypharr-key-{name}"))
        elif name in (was.get("mismatch") or []) and matching.get(name):
            alerts.append(message(f"Decypharr's {name} key matches .env again", "Nothing to do.", 2,
                                  tags=["white_check_mark"], sequence=f"decypharr-key-{name}"))
    return alerts, keys


def interval(text, default=600):
    """Seconds in a Go duration as Decypharr writes them ("10m", "30s", "1h")."""
    found = re.fullmatch(r"(\d+)([smh])", (text or "").strip())
    return int(found[1]) * {"s": 1, "m": 60, "h": 3600}[found[2]] if found else default


def sync_failures(log):
    """{debrid: [when, ...]} of Decypharr's "Failed to get remote" lines in `docker logs --timestamps`."""
    found = {}
    for line in re.sub(r"\x1b\[[0-9;]*m", "", log).splitlines():
        name = re.search(r"debrid=([\w-]+)", line)
        if "Failed to get remote" not in line or not name:
            continue
        try:
            found.setdefault(name[1], []).append(calendar.timegm(time.strptime(line[:19], "%Y-%m-%dT%H:%M:%S")))
        except ValueError:
            continue
    return found


def decypharr_log(seconds, run=subprocess.run):
    result = run(["docker", "logs", "--timestamps", "--since", f"{int(seconds)}s", SOURCE], capture_output=True,
                 text=True, timeout=60)
    return result.stdout + result.stderr


def sync_plan(failures, every, state, now):
    """(alerts, new state) from sync_failures() over the last SYNC_FAILS refreshes and a half (every:
    Decypharr's refresh interval): one alert when each of them failed for a debrid, one when it syncs again."""
    was = state.get("syncFailing") or []
    failing = sorted(name for name, times in failures.items()
                     if len(times) >= SYNC_FAILS and now - max(times) <= 1.5 * every)
    failing += [name for name in was if name not in failing and failures.get(name)
                and now - max(failures[name]) <= 1.5 * every]
    alerts = [message(
        f"Decypharr can't sync {name}", f"Its last {SYNC_FAILS} refreshes of the {name} list failed (\"Failed to get "
        f"remote\"), so new {name} downloads don't show up and its links aren't renewed. docker logs decypharr says "
        "why: \"Status: 403\" is the key, \"giving up after 4 attempt(s)\" is usually WARP (docker logs "
        "debrid-proxy).", 4, tags=["electric_plug"], sequence=f"decypharr-sync-{name}")
        for name in failing if name not in was]
    alerts += [message(f"Decypharr syncs {name} again", f"Its {name} list refreshes again.", 2,
                       tags=["white_check_mark"], sequence=f"decypharr-sync-{name}")
               for name in was if name not in failing]
    return alerts, sorted(failing)


class StayPut(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        """The answer is a redirect to the debrid's download link: enough to know there is one."""


def link_answer(folder, name, env, opener=None, log=decypharr_log):
    """What Decypharr says when asked for a file's download link: the host of the one it has, or its error,
    which it only logs. Addresses are cut to their host, as a debrid's can carry the account's key."""
    token = json.loads((Path(env.get("APPDATA_DIR") or "/srv/appdata") / "decypharr/auth.json").read_text())["api_token"]
    opener = opener or urllib.request.build_opener(StayPut).open
    url = (f"http://{ntfy['container_ip'](SOURCE)}:8282/api/browse/download/"
           + "/".join(urllib.parse.quote(part, safe="") for part in (folder, name)))
    asked = time.time()
    try:
        with opener(urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"}), timeout=15):
            return "Decypharr sent no link"
    except urllib.error.HTTPError as error:
        if error.code == 302:
            return f"Decypharr has one at {urllib.parse.urlsplit(error.headers.get('Location') or '').hostname}"
        code = error.code
    lines = [line for line in re.sub(r"\x1b\[[0-9;]*m", "", log(time.time() - asked + 5)).splitlines()
             if "Failed to get download link" in line and name in line]
    why = re.search(r'error=("(?:[^"\\]|\\.)*"|\S+)', lines[-1]) if lines else None
    return f"no link ({code}): " + (re.sub(r"(https?://[^/?#\s\"\\]+)\S*", r"\1/...", why[1]) if why else "no reason logged")


def explain(paths, env, run=unwaited, readlink=os.readlink, answer=link_answer, clock=time.monotonic,
            seconds=EXPLAIN_FOR):
    """A line per file that doesn't open: how its read fails, how fast (at once: Decypharr remembers the
    failure; seconds: it asked the debrid and was refused), and what Decypharr says of its link. The
    restart waits for this, so it's cut off after so many seconds, whatever hangs, and never raises."""
    found = {}

    def look():
        for path in paths:
            try:
                start = clock()
                result = run(["head", "-c", "65536", path], capture_output=True, timeout=10)
                read = ("opens now" if result.returncode == 0 else
                        result.stderr.decode(errors="replace").strip().rpartition(": ")[2]) + f" after {clock() - start:.1f} s"
            except Exception as error:
                read = type(error).__name__
            try:
                target = Path(readlink(path))
                link = answer(target.parent.name, target.name, env)
            except Exception as error:
                link = f"Decypharr not asked ({type(error).__name__})"
            found[path] = f"read: {read}; link: {link}"
    thread = threading.Thread(target=look, daemon=True)
    thread.start()
    thread.join(seconds)
    return [f"stuck: {path}: {found.get(path, 'out of time')}" for path in paths]


def notify(alert):
    ntfy["send"](alert)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print what it would do, restart nothing")
    args = ap.parse_args()

    path = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/homeserver-mount-watch")) / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    now = time.time()
    healed = state.get("healed", 0)
    stale = stale_source()
    reading = {}
    for name in PROVIDERS:
        if stale or crashed():  # Listing a crashed Decypharr's mount would hang this run.
            break
        reading[name] = content(samples(root=f"{MOUNT}/{name}"))
    env = ntfy["load_env"]()
    config = decypharr_config(env)
    rejected = {name: key_rejected(name, env[var]) for name, (var, *_rest) in ACCOUNTS.items() if env.get(var)}
    matching = keys_match(env, config)
    key_alerts, keys = key_plan(rejected, matching, state)
    every = max((interval(d.get("torrents_refresh_interval")) for d in config.get("debrids") or []), default=600)
    try:
        failures = sync_failures(decypharr_log((SYNC_FAILS + 0.5) * every))
        sync_alerts, sync_failing = sync_plan(failures, every, state, now)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"decypharr's log not read ({error})")
        failures, sync_alerts, sync_failing = {}, [], state.get("syncFailing") or []
    up = {name: f"{name} refuses the API key in .env" if rejected.get(name) else service_up(name)
          for name, answer in reading.items() if answer == "broken"}
    started = source_started()
    heal_content, content_alerts, content_state = content_plan(reading or "unknown", state, now, started, up)
    known_dead = state.get("deadFiles") or {}
    spot = []
    for files in () if stale or heal_content else (library_files(), waiting_downloads(now)):
        files = [path for path in files if path not in known_dead]
        spot += random.sample(files, min(SPOT, len(files)))
    if not stale and not heal_content:
        spot += [path for path in state.get("suspects") or {} if path not in spot and path not in known_dead]
    killers = []
    heal_stuck, stuck_alerts, stuck_state = stuck_plan(
        *spot_check(spot, zombie=crashed, killers=killers), state, now, started,
        up=lambda: not any(rejected.values()) and all(service_up(name) is True for name in PROVIDERS), watching=playing)
    if heal_stuck and not args.dry_run:
        print("\n".join(explain(stuck_state["stuckFiles"], env)), flush=True)
    killer_alerts, stuck_state["deadFiles"] = killer_plan(killers, stuck_state["deadFiles"], now)
    stale = stale or bool(killers)
    if not args.dry_run:
        kuma_push("Debrid mount", not stale, "dead" if stale else "lists files", env)
    heal_content = heal_content or heal_stuck
    content_alerts += stuck_alerts + killer_alerts + key_alerts + sync_alerts
    content_state.update(stuck_state)
    crashes = state.get("crashes") or []
    if (stale and now - healed >= RETRY) or killers or heal_content:
        # The readers are checked on the next run, once Decypharr's mount is back.
        healed = now
        status, restart, mount_state = {}, [], {k: v for k, v in state.items() if k not in ("containers", "eventsUntil")}
        alerts = content_alerts if heal_content else content_alerts + [message(
            "Restarted Decypharr", "It had stopped or crashed and left its mount dead, so nothing on debrid "
            "played. Started it on a clean mount; debrid titles play again in a minute or two. Nothing to do.",
            3, group="log", tags=["electric_plug"], sequence=RESTART)]
        if stale:
            crash_alerts, crashes = crash_plan(crashes, now)
            alerts = alerts + crash_alerts
        if not args.dry_run and not restart_source():
            alerts = alerts + [message(
                "Decypharr won't restart", "It wouldn't stop or start, so debrid titles don't play. docker ps -a; "
                "if it's Exited: fusermount3 -uz /srv/debrid, then docker compose start decypharr. Tried again in "
                "ten minutes.", 5, tags=["electric_plug"], sequence="debrid-mount")]
    else:
        status = {name: probe(name) for name in readers()}
        status.update({name: "dead" for name in stranded()})  # `docker restart` starts them
        restart, alerts, mount_state = plan(status, state, now, source_started())
        alerts += content_alerts
    # Containers: events since the last run (two minutes on the first), and the unhealthy ones now.
    # A failure here leaves the mount watch working and these events for the next run.
    try:
        seen = containers["events"](state.get("eventsUntil") or now - 120, now)
        oom = sorted({name for _t, name, action, _c in seen if action == "oom"})
        hung, container_alerts, container_state = containers["plan"](
            seen, containers["unhealthy"](), containers["limits"](oom), state.get("containers", {}), now)
        until = now
        hung += containers["nightly"](containers["started"](containers["NIGHTLY"]), now)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"container watch skipped ({error})")
        seen, hung, container_alerts = [], [], []
        container_state, until = state.get("containers", {}), state.get("eventsUntil")
    picked, noted = state.get("trackChoices") or [], state.get("trackLanguages") or {}
    if args.dry_run:
        print(json.dumps({"status": status, "content": reading, "answers": up, "spot": spot,
                          "keyRejected": rejected, "keysMatchDecypharr": matching,
                          "syncFailures": {name: len(times) for name, times in failures.items()},
                          "restart": restart + hung,
                          "alerts": alerts + container_alerts, "events": seen}, indent=2))
        return
    if stale:
        hung = [name for name in hung if name != SOURCE]  # Restarted above, or within ten minutes.
    if restart or hung:
        names = restart + hung
        try:
            after = containers["companions"](names)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            print(f"companions not found ({error}); their health check brings them back")
            after = []
        for batch in containers["restart_order"](names, after):
            if batch:
                subprocess.run(["docker", "restart", *batch], capture_output=True, timeout=300)
    choice_alerts = []
    if mark_variants(jellyfin_db(), env):
        choice_alerts, picked, noted = fix_choices(jellyfin_db(), picked, noted, now)
    for alert in alerts + container_alerts + choice_alerts:
        try:
            notify(alert)
        except (OSError, subprocess.CalledProcessError, IndexError) as error:
            print(f"ntfy: {alert['title']!r} not sent ({error})")
    path.write_text(json.dumps({**mount_state, **content_state, "healed": healed, "crashes": crashes, "keys": keys,
                                "syncFailing": sync_failing,
                                "containers": container_state, "eventsUntil": until, "trackChoices": picked,
                                "trackLanguages": noted}))


if __name__ == "__main__":
    main()
