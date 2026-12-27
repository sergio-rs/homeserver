#!/usr/bin/env python3
"""Download a series' episodes from Internet Archive items into a library folder of their own.

For dubs no indexer has, such as the Galician ones TVG broadcast, which fans keep on archive.org.
The files stay out of Sonarr and Decypharr.

    scripts/archive-import.py ITEM [ITEM...] --series "Dragon Ball Z" [--dry-run] [--notify]
    scripts/archive-import.py ITEM [ITEM...] --tvdb 252696 [--dry-run] [--notify]

With --series, episodes are numbered the way Sonarr numbers that series, so Jellyfin matches them
like the main library. With --tvdb, for a series whose broadcast numbering doesn't follow TVDB's
(TVG's Doraemon pairs stories differently), every episode goes in season 1 under the file's own
number, with an .nfo giving the title in the file name, so Jellyfin doesn't show TVDB's titles.

Each item's videos are read for their absolute episode number (the first group of three digits
in the name, or --number). Downloads are checked against the item's MD5 and complete files are
skipped, so the command can be run again after an interruption. Files go to GALEGO_DIR (or
--library), where Jellyfin's "Galego" library reads them. --notify sends the outcome to the
phone (NTFY_MEDIA_TOPIC).

Every run is remembered in GALEGO_DIR/.archive-import.json until it completes. Timers installed
by scripts/archive-import-timers.sh (from bootstrap-host.sh, through local/host.sh) then keep it going:

    scripts/archive-import.py --resume   # every 2 hours: restart stopped runs, warn about stalls,
                                         # set the .nfo titles of new episodes in Jellyfin
    scripts/archive-import.py --status   # daily: progress of unfinished runs, to the phone
"""
import argparse
import concurrent.futures
import fcntl
import hashlib
import json
import re
import runpy
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape, unescape

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
ENV_FILE = ROOT / ".env"
ARCHIVE = "https://archive.org"
# archive.org limits each connection to a few hundred KB/s; several at once add up.
JOBS = 4
# archive.org sometimes stalls a download for minutes; each retry resumes the partial file.
ATTEMPTS = 5
# A running download with no new episode for this long gets a warning on the phone.
STALL = 3 * 3600
# Restarts in a row without a new episode before --resume gives up on a run (and says so).
RESTARTS = 3
QUEUE = ".archive-import.json"
# GALEGO_DIR inside the Jellyfin container (stacks/media/compose.yaml).
JELLYFIN_PATH = "/media/galego"
# Jellyfin rescans the Galego library at most this often while episodes keep finishing.
SCAN_EVERY = 600
# Preferred first: archive.org's own .ia.mp4 derivatives are left out.
VIDEO_TYPES = (".mp4", ".mkv", ".avi", ".ts")


def load_env():
    env = {}
    for line in ENV_FILE.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()  # ./homeserver writes '…' around a value with a space
            env[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] == "'" else v.strip('"')
    return env


def container_ip(name):
    return subprocess.run(
        ["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name],
        capture_output=True, text=True, check=True).stdout.strip()


def get_json(url, headers=None):
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=120) as resp:
        return json.load(resp)


def item_episodes(items, number=r"(\d{3})"):
    """{absolute number: (item, file)} from archive.org metadata {item: [file, ...]}, one file per
    episode: the first item listing it, in the preferred type."""
    found = {}
    for item, files in items.items():
        for file in files:
            name = file["name"]
            if ".ia." in name or not name.lower().endswith(VIDEO_TYPES):
                continue
            match = re.search(number, Path(name).name)
            if not match:
                continue
            episode, rank = int(match.group(1)), VIDEO_TYPES.index(Path(name).suffix.lower())
            if episode not in found or (found[episode][0] == item and rank < found[episode][2]):
                found[episode] = (item, file, rank)
    return {episode: (item, file) for episode, (item, file, _) in found.items()}


def episode_path(series, season, episode, suffix):
    """Where Jellyfin finds an episode: the folder the main library uses, Sonarr's numbering."""
    folder = f"{series['title']} ({series['year']}) [tvdbid-{series['tvdbId']}]"
    return Path(folder) / f"Season {season:02d}" / f"{series['title']} - S{season:02d}E{episode:02d}{suffix}"


def file_title(name, number=r"(\d{3})"):
    """The episode title a file name carries after its number, or None.

    "Doraemon.ep.597-O_Deus_da_Riqueza-O_Robocoche_Caprichoso.mp4" gives "O Deus da Riqueza /
    O Robocoche Caprichoso"; tags in brackets and words joined by a hyphen ("Da-lo") are kept apart.
    """
    stem = Path(name).stem
    match = re.search(number, stem)
    rest = re.sub(r"[\[(][^\])]*[\])]", " ", stem[match.end():] if match else stem)
    rest = re.sub(r"[._]+", " ", rest)
    rest = re.sub(r"(?<=[a-záéíóúñ])-(?=[A-ZÁÉÍÓÚÑ])", " / ", rest)
    rest = re.sub(r"\s+", " ", rest).strip(" -,")
    return rest or None


def episode_nfo(title, season, episode):
    # Locked, or a metadata refresh replaces the title with TVDB/TMDB's for that number, which
    # belongs to a different episode in broadcast order.
    return ('<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n<episodedetails>\n'
            f"  <title>{escape(title)}</title>\n  <season>{season}</season>\n  <episode>{episode}</episode>\n"
            "  <lockdata>true</lockdata>\n</episodedetails>\n")


def notify(env, alert):
    """Send an ntfy message(); a plain text is the daily progress, sent only when it changed."""
    if isinstance(alert, str):
        sent = Path(env.get("GALEGO_DIR", "/srv/media/library/galego")) / ".progress-sent"
        if sent.exists() and sent.read_text() == alert:
            return
        try:
            sent.write_text(alert)
        except OSError:
            pass
        alert = ntfy["message"]("Galego downloads", alert, 2, group="media", tags=["tv"])
    try:
        ntfy["send"](alert, env, f"http://{container_ip('ntfy')}:8080/")
    except OSError as error:
        print(f"ntfy: {error}", flush=True)


def finished_message(title, text):
    """A series all downloaded, for the library group."""
    return ntfy["message"](f"{title} is in Galego", text, 3, group="media", tags=["tv"],
                           click=ntfy["link"]("jellyfin"))


def slug(items):
    return re.sub(r"[^A-Za-z0-9]+", "-", " ".join(items))[:60].strip("-")


def hold(path):
    """An exclusive lock on path while the returned file stays open, or None if someone holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def update_queue(queue, change):
    """Apply change(entries) to the queue file under its own lock; the runs share it."""
    with open(queue.with_suffix(".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        entries = json.loads(queue.read_text()) if queue.exists() else {}
        result = change(entries)
        tmp = queue.with_suffix(".tmp")
        tmp.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n")
        tmp.replace(queue)
        return result


def finished(folder):
    return sum(1 for f in folder.rglob("*") if f.suffix.lower() in VIDEO_TYPES) if folder.exists() else 0


def resume(queue, entries, now, running, start, send):
    """Restart unfinished runs that stopped (a reboot, a crash) and warn once about runs that have
    gone STALL seconds without a new episode. running(key) says whether a run holds its lock."""
    for key, entry in entries.items():
        if entry.get("done") or entry.get("gave_up"):
            continue
        count = finished(queue.parent / entry["folder"])
        if not running(key):
            restarts = entry.get("restarts", 0) + 1 if count <= entry.get("seen", -1) else 1
            if restarts > RESTARTS:
                send(ntfy["message"](f"{entry['title']} download stopped",
                                     f"At {count} of {entry['total']} episodes: {RESTARTS} restarts brought nothing new,"
                                     " so it's left alone. Run it by hand to try again.", 3, tags=["warning"]))
                entry["gave_up"] = True
                continue
            start(key, entry["args"])
            send(ntfy["message"](f"Restarted the {entry['title']} download",
                                 f"It had stopped (a reboot or a crash) at {count} of {entry['total']} episodes.", 2,
                                 group="log", tags=["arrows_counterclockwise"]))
            entry.update(seen=count, since=now, warned=False, restarts=restarts)
        elif count > entry.get("seen", -1):
            entry.update(seen=count, since=now, warned=False)
        elif now - entry.get("since", now) > STALL and not entry.get("warned"):
            send(ntfy["message"](f"{entry['title']} download stalled",
                                 f"No new episode in {STALL // 3600} hours; {count} of {entry['total']} downloaded."
                                 " archive.org may be slow or the files gone.", 3, tags=["warning"]))
            entry["warned"] = True


def status(queue, entries, running):
    """One line per unfinished run, for the daily message; empty when everything is done."""
    return [f"{entry['title']}: {finished(queue.parent / entry['folder'])} of {entry['total']}"
            f" ({'downloading' if running(key) else 'stopped'})"
            for key, entry in entries.items() if not entry.get("done") and not entry.get("gave_up")]


def jellyfin(env):
    """call(method, path, body=None) against Jellyfin's API, as the API key."""
    base = f"http://{container_ip('jellyfin')}:8096"
    def call(method, path, body=None):
        req = urllib.request.Request(base + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f'MediaBrowser Token="{env.get("JELLYFIN_API_KEY", "")}"'})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read()
        return json.loads(data) if data else None
    return call


def nfo_titles(library):
    """{video path inside Jellyfin: (title, season, episode)} from the .nfo files archive-import writes."""
    titles = {}
    for nfo in library.rglob("*.nfo"):
        fields = dict(re.findall(r"<(title|season|episode)>(.*)</\1>", nfo.read_text()))
        video = next((v for v in (nfo.with_suffix(t) for t in VIDEO_TYPES) if v.exists()), None)
        if len(fields) == 3 and video:
            titles[f"{JELLYFIN_PATH}/{video.relative_to(library).as_posix()}"] = (
                unescape(fields["title"]), int(fields["season"]), int(fields["episode"]))
    return titles


def jellyfin_titles(call, titles):
    """Give Jellyfin's episodes their .nfo titles and numbers and lock them, as editing one does.
    Jellyfin doesn't read these .nfo files: it shows TMDB's title for the number, which belongs to
    another episode in TVG's broadcast order. Returns how many episodes changed."""
    folder = next(f for f in call("GET", "/Library/VirtualFolders") if JELLYFIN_PATH in f["Locations"])
    admin = next(u for u in call("GET", "/Users") if u["Policy"]["IsAdministrator"])
    episodes = call("GET", f"/Items?ParentId={folder['ItemId']}&Recursive=true&IncludeItemTypes=Episode"
                           "&Fields=Path&Limit=10000")["Items"]
    changed = 0
    for episode in episodes:
        if episode.get("Path") not in titles:
            continue
        title, season, number = titles[episode["Path"]]
        item = call("GET", f"/Items/{episode['Id']}?userId={admin['Id']}")
        wanted = {"Name": title, "ParentIndexNumber": season, "IndexNumber": number, "LockData": True}
        if all(item.get(key) == value for key, value in wanted.items()):
            continue
        # TMDB's overview describes the other episode too.
        item.update(wanted, Overview="")
        call("POST", f"/Items/{episode['Id']}", item)
        changed += 1
    return changed


def apply_titles(env, library):
    try:
        titles = nfo_titles(library)
        if titles:
            jellyfin_titles(jellyfin(env), titles)
    except (OSError, StopIteration, ValueError, KeyError) as error:
        print(f"jellyfin titles: {error}", flush=True)


def jellyfin_scan(env):
    """Rescan Jellyfin's library for GALEGO_DIR. Its folder watch misses files renamed into place
    from .part, and so does /Library/Media/Updated; a library scan finds them."""
    base = f"http://{container_ip('jellyfin')}:8096"
    headers = {"Authorization": f'MediaBrowser Token="{env.get("JELLYFIN_API_KEY", "")}"'}
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{base}/Library/VirtualFolders", headers=headers),
                                    timeout=30) as resp:
            folder = next(f for f in json.load(resp) if JELLYFIN_PATH in f["Locations"])
        urllib.request.urlopen(urllib.request.Request(
            # Default modes, as a library scan uses: without them new episodes get no metadata.
            f"{base}/Items/{folder['ItemId']}/Refresh?Recursive=true&MetadataRefreshMode=Default"
            "&ImageRefreshMode=Default", data=b"", method="POST",
            headers=headers), timeout=30).close()
    except (OSError, StopIteration, ValueError) as error:
        print(f"jellyfin: {error}", flush=True)


def md5(path):
    digest = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(item, file, target):
    """Fetch one file to target via a .part file, resuming a partial one. True if it checks out."""
    if target.exists() and target.stat().st_size == int(file["size"]):
        return True
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    done = part.stat().st_size if part.exists() else 0
    url = f"{ARCHIVE}/download/{item}/{urllib.parse.quote(file['name'])}"
    req = urllib.request.Request(url, headers={"Range": f"bytes={done}-"} if done else {})
    with urllib.request.urlopen(req, timeout=120) as resp, open(part, "ab" if resp.status == 206 else "wb") as out:
        while chunk := resp.read(1 << 20):
            out.write(chunk)
    if file.get("md5") and md5(part) != file["md5"]:
        part.unlink()
        return False
    part.rename(target)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("items", nargs="*", help="archive.org item identifiers")
    parser.add_argument("--resume", action="store_true", help="restart stopped runs, warn about stalls")
    parser.add_argument("--status", action="store_true", help="send the progress of unfinished runs")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--series", help="the series' title in Sonarr, for Sonarr's numbering")
    which.add_argument("--tvdb", type=int, help="the series' TVDB id, numbered as the files are")
    parser.add_argument("--number", default=r"(\d{3})", help="regex whose first group is the absolute episode")
    parser.add_argument("--library", help="destination folder (default: GALEGO_DIR from .env)")
    parser.add_argument("--jobs", type=int, default=JOBS, help="downloads at once")
    parser.add_argument("--notify", action="store_true", help="send the outcome to the phone")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    env = load_env()
    queue = Path(env.get("GALEGO_DIR", "/srv/media/library/galego")) / QUEUE

    def running(key):
        lock = hold(queue.parent / f".archive-import-{slug(key.split())}.lock")
        if lock:
            lock.close()
        return lock is None

    if args.resume or args.status:
        if args.status:
            lines = status(queue, json.loads(queue.read_text()) if queue.exists() else {}, running)
            if lines:
                notify(env, "\n".join(lines))
            return
        def start(key, argv):
            log = open(queue.parent / f".archive-import-{slug(key.split())}.log", "a")
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *argv], stdout=log,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        update_queue(queue, lambda entries: resume(queue, entries, time.time(), running, start,
                                                   lambda text: notify(env, text)))
        # Also titles the episodes the last scan of a finished run added.
        apply_titles(env, queue.parent)
        return
    if not args.items or not (args.series or args.tvdb):
        parser.error("give the archive.org items and --series or --tvdb")
    library = Path(args.library or queue.parent)
    base, headers = f"http://{container_ip('sonarr')}:8989/api/v3", {"X-Api-Key": env["SONARR_API_KEY"]}
    episodes = item_episodes({item: get_json(f"{ARCHIVE}/metadata/{item}")["files"] for item in args.items},
                             args.number)
    if args.tvdb:
        # Only looked up, never added: Sonarr would start searching for it.
        series = get_json(f"{base}/series/lookup?term=tvdb:{args.tvdb}", headers)[0]
        # TVDB tells same-named shows apart with the year in the title ("Doraemon (1979)").
        series["title"] = re.sub(rf"\s*\({series['year']}\)$", "", series["title"])
        numbering = {n: (1, n) for n in episodes if n > 0}
    else:
        series = next((s for s in get_json(f"{base}/series", headers) if s["title"].lower() == args.series.lower()), None)
        if not series:
            sys.exit(f"{args.series!r} is not in Sonarr")
        numbering = {e["absoluteEpisodeNumber"]: (e["seasonNumber"], e["episodeNumber"])
                     for e in get_json(f"{base}/episode?seriesId={series['id']}", headers)
                     if e.get("absoluteEpisodeNumber") and e["seasonNumber"] > 0}
    unknown = sorted(set(episodes) - set(numbering))
    missing = sorted(set(numbering) - set(episodes))
    print(f"{len(episodes)} episodes found; not in Sonarr: {unknown or 'none'}; none found for: {missing or 'none'}")
    plan = {absolute: (*episodes[absolute], library / episode_path(
                series, *numbering[absolute], Path(episodes[absolute][1]["name"]).suffix.lower()))
            for absolute in sorted(set(episodes) & set(numbering))}
    if args.dry_run:
        for absolute, (item, file, target) in plan.items():
            title = f" ({file_title(file['name'], args.number)})" if args.tvdb else ""
            print(f"{absolute:03d} {file['name']} -> {target.relative_to(library)}{title}")
        return
    lock = hold(queue.parent / f".archive-import-{slug(args.items)}.lock")
    if not lock:
        sys.exit("Already running for these items.")
    key = " ".join(args.items)
    folder = str(episode_path(series, 1, 1, "").parts[0]) if library == queue.parent else None
    if folder:
        argv = [a for a in sys.argv[1:] if a != "--dry-run"]
        update_queue(queue, lambda entries: entries.update({key: {
            **entries.get(key, {}), "args": argv, "title": series["title"], "folder": folder,
            "total": len(plan), "done": False, "gave_up": False}}))
    if args.tvdb:
        for absolute, (item, file, target) in plan.items():
            nfo = target.with_suffix(".nfo")
            text = episode_nfo(file_title(file["name"], args.number) or f"Episodio {absolute}", *numbering[absolute])
            if not nfo.exists() or nfo.read_text() != text:
                nfo.parent.mkdir(parents=True, exist_ok=True)
                nfo.write_text(text)

    scanned = [0.0]
    scan_lock = threading.Lock()

    def scan(force=False):
        with scan_lock:
            if force or time.time() - scanned[0] >= SCAN_EVERY:
                scanned[0] = time.time()
                # Titles for the episodes the previous scan added, then the next scan.
                apply_titles(env, library)
                jellyfin_scan(env)

    def fetch(absolute):
        item, file, target = plan[absolute]
        fresh = not target.exists()
        for attempt in range(1, ATTEMPTS + 1):
            try:
                ok = download(item, file, target)
            except OSError as error:
                ok = False
                print(f"{absolute:03d} attempt {attempt}: {error}", flush=True)
            if ok:
                break
        print(f"{absolute:03d} {'ok' if ok else 'FAILED'} {target.name}", flush=True)
        if ok and fresh and folder:
            scan()
        return ok

    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        failed = [absolute for absolute, ok in zip(plan, pool.map(fetch, plan)) if not ok]
    if folder:
        scan(force=True)
        update_queue(queue, lambda entries: entries[key].update(done=not failed))
    if args.notify:
        if failed:
            notify(env, ntfy["message"](f"{series['title']}: {len(failed)} episodes failed",
                                        f"{len(plan) - len(failed)} of {len(plan)} downloaded; failed: {failed}. Run it"
                                        " again to retry.", 3, group="media", tags=["warning"]))
        else:
            notify(env, finished_message(series["title"], f"All {len(plan)} episodes downloaded, in Jellyfin's"
                                                          " Galego library."))
    if failed:
        sys.exit(f"{len(failed)} failed, run again to retry: {failed}")


if __name__ == "__main__":
    main()
