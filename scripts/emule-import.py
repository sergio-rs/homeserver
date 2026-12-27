#!/usr/bin/env python3
"""Download a series' episodes from eMule (ed2k links) into the Galego library.

For dubs fans only share on eMule (a fan forum's topics that list one ed2k link per episode).
aMule (the `amule` container) downloads them; the files stay out of Sonarr.

    scripts/emule-import.py LINKS --series "Dragon Ball GT" [--match exemplo99] [--episodes 49-51] [--dry-run]
    scripts/emule-import.py --sync     # every 10 minutes: file finished episodes, rescan Jellyfin
    scripts/emule-import.py --status   # daily: progress of unfinished series, to the phone (and here)

LINKS is a text file with ed2k://|file|...| links (anything else in it is ignored). Each link's
absolute episode number is the first standalone number of up to three digits in its file name
(or --number), numbered the way Sonarr numbers the series, as scripts/archive-import.py does.
--match keeps only the links whose name matches (one release when a topic has several); when an
episode still has more than one, the highest "V2"-style version wins.

Adding queues the links in aMule and remembers them in GALEGO_DIR/.emule-import.json. --sync,
from the timer that scripts/archive-import-timers.sh installs, hardlinks each finished file from
EMULE_DIR/incoming to its place in GALEGO_DIR (same filesystem: no extra space, and aMule keeps
sharing it), rescans Jellyfin's Galego library and tells the phone when a series is complete.
"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("archive_import", ROOT / "scripts/archive-import.py")
archive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archive)

QUEUE = ".emule-import.json"
CONTAINER = "amule"
# KiB/s; aMule's default is unlimited, which would crowd out Jellyfin streams leaving the house.
UPLOAD_LIMIT = 500
# Only video is ever filed into the library: a fake "episode" can't be anything that runs.
VIDEO_TYPES = (".mkv", ".mp4", ".avi", ".ogm")
NUMBER = r"(?<![\dx])(\d{1,3})(?![\dx])"


def parse_links(text):
    """[{"name", "size", "hash", "link"}] for every ed2k file link in text, in order."""
    links = []
    for match in re.finditer(r"ed2k://\|file\|([^|]+)\|(\d+)\|([0-9A-Fa-f]{32})\|[^\s\"'<>]*", text):
        name, size, digest = match.groups()
        links.append({"name": urllib.parse.unquote(name), "size": int(size), "hash": digest.upper(),
                      "link": match.group(0)})
    return links


def version(name):
    match = re.search(r"\bV(\d+)\b", name, re.IGNORECASE)
    return int(match.group(1)) if match else 1


def link_episodes(links, number=NUMBER, match=None):
    """{absolute number: link}, video files only, the highest version of each episode."""
    found = {}
    for link in links:
        name = link["name"]
        if not name.lower().endswith(VIDEO_TYPES) or (match and not re.search(match, name, re.IGNORECASE)):
            continue
        found_number = re.search(number, name)
        if not found_number:
            continue
        episode = int(found_number.group(1))
        if episode not in found or version(name) > version(found[episode]["name"]):
            found[episode] = link
    return found


def episode_range(text):
    """"49-51,60" -> {49, 50, 51, 60}."""
    wanted = set()
    for part in text.split(","):
        first, _, last = part.strip().partition("-")
        wanted.update(range(int(first), int(last or first) + 1))
    return wanted


def sync(queue, entries, incoming, link=os.link):
    """Hardlink finished downloads into the library. Returns (filed, completed series)."""
    library = queue.parent
    before = {e["series"] for e in entries.values() if not e.get("done")}
    filed = 0
    for entry in entries.values():
        if entry.get("done"):
            continue
        source = incoming / entry["name"]
        if not source.is_file() or source.stat().st_size != entry["size"]:
            continue
        target = library / entry["target"]
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            link(source, target)
            filed += 1
        entry["done"] = True
    after = {e["series"] for e in entries.values() if not e.get("done")}
    return filed, sorted(before - after)


def status(entries):
    """One line per unfinished series, for the daily message; empty when everything is done."""
    series = {}
    for entry in entries.values():
        done, total = series.get(entry["series"], (0, 0))
        series[entry["series"]] = (done + bool(entry.get("done")), total + 1)
    return [f"{title}: {done} of {total} (eMule)" for title, (done, total) in series.items() if done < total]


def running(run=subprocess.run):
    """Whether the aMule container is up; it's off unless COMPOSE_PROFILES has emule."""
    result = run(["docker", "inspect", "-f", "{{.State.Running}}", CONTAINER], capture_output=True, text=True)
    return result.returncode == 0 and result.stdout.strip() == "true"


def amulecmd(command):
    """Run an amulecmd command in the container; it reads the password from remote.conf. Adding a
    link aMule already has, finished or not, succeeds without downloading it again."""
    result = subprocess.run(["docker", "exec", "-u", "amule", "-w", "/home/amule", CONTAINER,
                             "amulecmd", "-c", command], capture_output=True, text=True)
    output = result.stdout + result.stderr
    if result.returncode or "Operation was successful" not in output:
        raise RuntimeError(f"amulecmd {command.split()[0]}: {output.strip().splitlines()[-1:]}")
    return output


def sonarr_numbering(env, title):
    """(series, {absolute: (season, episode)}) from Sonarr, as archive-import --series does."""
    base, headers = f"http://{archive.container_ip('sonarr')}:8989/api/v3", {"X-Api-Key": env["SONARR_API_KEY"]}
    series = next((s for s in archive.get_json(f"{base}/series", headers) if s["title"].lower() == title.lower()), None)
    if not series:
        sys.exit(f"{title!r} is not in Sonarr")
    return series, {e["absoluteEpisodeNumber"]: (e["seasonNumber"], e["episodeNumber"])
                    for e in archive.get_json(f"{base}/episode?seriesId={series['id']}", headers)
                    if e.get("absoluteEpisodeNumber") and e["seasonNumber"] > 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("links", nargs="?", help="text file with the ed2k links")
    parser.add_argument("--sync", action="store_true", help="file finished episodes into the library")
    parser.add_argument("--status", action="store_true", help="send the progress of unfinished series")
    parser.add_argument("--series", help="the series' title in Sonarr, for Sonarr's numbering")
    parser.add_argument("--match", help="regex: only links whose file name matches")
    parser.add_argument("--episodes", help="only these absolute episodes, e.g. 49-51,60")
    parser.add_argument("--number", default=NUMBER, help="regex whose first group is the absolute episode")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    env = archive.load_env()
    queue = Path(env.get("GALEGO_DIR", "/srv/media/library/galego")) / QUEUE
    incoming = Path(env.get("EMULE_DIR", "/srv/media/emule")) / "incoming"

    if args.status:
        lines = status(json.loads(queue.read_text()) if queue.exists() else {})
        # Printed too, so a run by hand shows it.
        print("\n".join(lines) or "Every queued episode is filed.", flush=True)
        if lines:
            archive.notify(env, "\n".join(lines))
        return
    if args.sync:
        filed, completed = archive.update_queue(queue, lambda entries: sync(queue, entries, incoming))
        if filed:
            print(f"{filed} episodes filed", flush=True)
            archive.jellyfin_scan(env)
        for title in completed:
            archive.notify(env, archive.finished_message(title, "Every episode downloaded from eMule, in Jellyfin's"
                                                                " Galego library."))
        if not running():
            return  # aMule is off (the emule profile): nothing to set
        try:
            # Kept in amule.conf only when amuled shuts down cleanly, so set again every time.
            amulecmd(f"set bwlimit up {UPLOAD_LIMIT}")
        except (OSError, RuntimeError) as error:
            print(error, flush=True)
        return
    if not args.links or not args.series:
        parser.error("give the links file and --series")

    series, numbering = sonarr_numbering(env, args.series)
    episodes = link_episodes(parse_links(Path(args.links).read_text()), args.number, args.match)
    if args.episodes:
        episodes = {n: link for n, link in episodes.items() if n in episode_range(args.episodes)}
    unknown = sorted(set(episodes) - set(numbering))
    print(f"{len(episodes)} episodes found; not in Sonarr: {unknown or 'none'}")
    plan = {n: (episodes[n], archive.episode_path(series, *numbering[n], Path(episodes[n]["name"]).suffix.lower()))
            for n in sorted(set(episodes) & set(numbering))}
    for n, (link, target) in plan.items():
        print(f"{n:03d} {link['name']} -> {target}")
    if args.dry_run or not plan:
        return
    amulecmd(f"set bwlimit up {UPLOAD_LIMIT}")
    for n, (link, target) in plan.items():
        amulecmd(f"add {link['link']}")
        archive.update_queue(queue, lambda entries: entries.setdefault(link["hash"], {
            "series": series["title"], "name": link["name"], "size": link["size"], "target": str(target)}))
    print(f"{len(plan)} links added to aMule; the timer files them as they finish.")


if __name__ == "__main__":
    main()
