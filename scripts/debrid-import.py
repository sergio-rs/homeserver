#!/usr/bin/env python3
"""Import a pack that Real-Debrid has cached into a Sonarr series by hand.

For the cases automatic grabs can't handle: a pack Sonarr can't parse, one Decypharr rejects, or
replacing a whole series with a release that has the wanted subtitles. It does what Decypharr
does for a grab: the pack is added to the Real-Debrid account (videos only), its files are
symlinked from the mount into the download folder, Sonarr imports them and Jellyfin rescans.

    scripts/debrid-import.py MAGNET_OR_HASH --series "Bleach" [--seasons 3-16] [--missing-only] [--dry-run]

Nothing is downloaded: a pack that isn't fully cached is removed from the account again. Existing
episode files are replaced unless --missing-only is given. Sonarr decides which episode each file
is; files it can't place are listed and left out.
"""
import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
RD_API = "https://api.real-debrid.com/rest/1.0"
VIDEO_TYPES = (".mkv", ".mp4", ".avi", ".m4v", ".ts", ".webm")
# Sonarr only maps episodes itself for small folders; larger ones come back as a bare file list.
CHUNK = 40
# Decypharr lists new account torrents on its next refresh (torrents_refresh_interval, 10m).
MOUNT_WAIT = 900


def load_env():
    env = {}
    for line in ENV_FILE.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()  # ./homeserver writes '…' around a value with a space
            env[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] == "'" else v.strip('"')
    return env


def container_ip(name):
    result = subprocess.run(
        ["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", name],
        capture_output=True, text=True, check=True)
    networks = json.loads(result.stdout)
    for network in [networks.get("proxy", {})] + list(networks.values()):
        if network.get("IPAddress"):
            return network["IPAddress"]
    sys.exit(f"container {name} is not running")


def http(method, url, body=None, headers=None, form=None, timeout=600):
    data = json.dumps(body).encode() if body is not None else None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        # Real-Debrid URLs carry no secret, but its error body says why (e.g. infringing_file).
        raise RuntimeError(f"{method} {url.split('?')[0]} -> {e.code}: {e.read().decode(errors='replace')[:200]}") from None
    return json.loads(raw) if raw else None


def infohash(value):
    match = re.search(r"\b([a-fA-F0-9]{40})\b", value)
    if not match:
        sys.exit("Expected a magnet link or a 40-character infohash")
    return match.group(1).lower()


def season_set(spec):
    """'3-16' or '1,2,5-7' -> {numbers}; None for every season."""
    if not spec:
        return None
    seasons = set()
    for part in spec.split(","):
        first, _, last = part.partition("-")
        seasons.update(range(int(first), int(last or first) + 1))
    return seasons


def choose(items, series_id, seasons=None, have=(), fallback_quality=None, fallback_group=None):
    """Split Sonarr's import preview into (files for the import command, [(name, why skipped)])."""
    files, skipped = [], []
    for item in items:
        episodes = item.get("episodes") or []
        if (item.get("series") or {}).get("id") != series_id or not episodes:
            reason = "not recognised as an episode of this series"
        elif item.get("rejections"):
            reason = "; ".join(r["reason"] for r in item["rejections"])
        elif seasons is not None and any(e["seasonNumber"] not in seasons for e in episodes):
            reason = "season not requested"
        elif any(e["id"] in have for e in episodes):
            reason = "already in the library"
        else:
            quality = item["quality"]
            if quality["quality"]["name"] == "Unknown" and fallback_quality:
                quality = fallback_quality
            files.append({"path": item["path"], "seriesId": series_id, "episodeIds": [e["id"] for e in episodes],
                          "quality": quality, "languages": item["languages"],
                          "releaseGroup": item.get("releaseGroup") or fallback_group, "indexerFlags": 0,
                          "releaseType": item.get("releaseType") or "singleEpisode",
                          "season": episodes[0]["seasonNumber"]})
            continue
        skipped.append((item.get("name") or Path(item["path"]).name, reason))
    return files, skipped


def cached_torrent(key, infohash_):
    """Return the account's torrent info for a fully cached pack, adding it (videos only) if needed."""
    auth = {"Authorization": f"Bearer {key}"}
    page = 1
    while True:
        torrents = http("GET", f"{RD_API}/torrents?limit=100&page={page}", headers=auth) or []
        for t in torrents:
            if t["hash"].lower() == infohash_ and t["status"] == "downloaded":
                return http("GET", f"{RD_API}/torrents/info/{t['id']}", headers=auth)
        if len(torrents) < 100:
            break
        page += 1
    added = http("POST", f"{RD_API}/torrents/addMagnet", headers=auth,
                 form={"magnet": f"magnet:?xt=urn:btih:{infohash_}"})
    info = http("GET", f"{RD_API}/torrents/info/{added['id']}", headers=auth)
    videos = [str(f["id"]) for f in info["files"] if f["path"].lower().endswith(VIDEO_TYPES)]
    if videos:
        http("POST", f"{RD_API}/torrents/selectFiles/{added['id']}", headers=auth, form={"files": ",".join(videos)})
    for _ in range(10):
        info = http("GET", f"{RD_API}/torrents/info/{added['id']}", headers=auth)
        if info["status"] == "downloaded":
            return info
        time.sleep(2)
    http("DELETE", f"{RD_API}/torrents/delete/{added['id']}", headers=auth)
    sys.exit(f"Real-Debrid doesn't have this pack cached (status: {info['status']}); removed it again.")


def pick_folder(folders, wanted, name):
    """The folder holding exactly the pack's videos. Packs of one show share file names, so a
    season pack's episodes also turn up in the complete-series folder."""
    matches = [folder for folder, videos in folders if videos == wanted]
    return next((f for f in matches if f.name == name), matches[0] if matches else None)


def mount_folder(env, info):
    """The pack's folder on the Decypharr mount; its name can differ from Real-Debrid's."""
    wanted = {Path(f["path"]).name for f in info["files"] if f["selected"] and f["path"].lower().endswith(VIDEO_TYPES)}
    sample = next(iter(wanted))
    root = Path(env["DEBRID_MOUNT"]) / "__all__"
    deadline = time.time() + MOUNT_WAIT
    while True:
        folders = [(folder, {p.name for p in folder.rglob("*") if p.name.lower().endswith(VIDEO_TYPES)})
                   for folder in root.iterdir() if (folder / sample).exists()]
        found = pick_folder(folders, wanted, info["filename"])
        if found:
            return found
        if time.time() > deadline:
            sys.exit(f"The pack did not appear under {root} within {MOUNT_WAIT // 60} minutes")
        print("  waiting for the pack to appear on the mount...", flush=True)
        time.sleep(30)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pack", help="magnet link or infohash")
    parser.add_argument("--series", required=True, help="series title as shown in Sonarr")
    parser.add_argument("--seasons", help="seasons to import, e.g. 3-16 or 1,2 (default: all)")
    parser.add_argument("--missing-only", action="store_true", help="keep episodes that already have a file")
    parser.add_argument("--dry-run", action="store_true", help="show what would be imported")
    args = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True)
    env = load_env()

    sonarr = f"http://{container_ip('sonarr')}:8989/api/v3"
    key = {"X-Api-Key": env["SONARR_API_KEY"]}
    matches = [s for s in http("GET", f"{sonarr}/series", headers=key) if s["title"].lower() == args.series.lower()]
    if len(matches) != 1:
        sys.exit(f"No single Sonarr series is called '{args.series}'")
    series = matches[0]
    have = set()
    if args.missing_only:
        have = {e["id"] for e in http("GET", f"{sonarr}/episode?seriesId={series['id']}", headers=key) if e["hasFile"]}

    info = cached_torrent(env["REAL_DEBRID_API_KEY"], infohash(args.pack))
    print(f"Real-Debrid: '{info['filename']}' is cached.")
    source = mount_folder(env, info)
    videos = sorted(p for p in source.rglob("*") if p.name.lower().endswith(VIDEO_TYPES))

    # The quality usually lives in the pack name, not in "Show - 012 - Title.mkv".
    parsed = http("GET", f"{sonarr}/parse?title=" + urllib.parse.quote(f"{series['title']} S01E01 {info['filename']}"),
                  headers=key)
    fallback = (parsed.get("parsedEpisodeInfo") or {}).get("quality")
    if fallback and fallback["quality"]["name"] == "Unknown":
        fallback = None

    group = re.match(r"\[([^\]]+)\]", info["filename"])
    group = group and group.group(1)

    downloads = Path(env["LIBRARY_DIR"]) / "downloads" / "sonarr"
    staged, files, skipped = [], [], []
    try:
        for index in range(0, len(videos), CHUNK):
            folder = downloads / f"{series['title']} - {info['filename'][:80]} (manual {index // CHUNK + 1})"
            folder.mkdir(parents=True, exist_ok=True)
            staged.append(folder)
            for video in videos[index:index + CHUNK]:
                link = folder / video.name
                if not link.is_symlink():
                    link.symlink_to(video)
            preview = http("GET", f"{sonarr}/manualimport?filterExistingFiles=false&folder="
                           + urllib.parse.quote(str(folder)), headers=key)
            print(f"  Sonarr checked {min(index + CHUNK, len(videos))} of {len(videos)} files")
            chosen, left = choose(preview, series["id"], season_set(args.seasons), have, fallback, group)
            files += chosen
            skipped += left

        by_season = {}
        for f in files:
            by_season.setdefault(f.pop("season"), []).append(f)
        print("Episodes to import: " + (", ".join(f"S{s:02d}: {len(v)}" for s, v in sorted(by_season.items())) or "none"))
        for name, reason in skipped:
            print(f"  skipped {name}: {reason}")
        if args.dry_run or not files:
            return

        for season, batch in sorted(by_season.items()):
            command = http("POST", f"{sonarr}/command", {"name": "ManualImport", "importMode": "move", "files": batch}, key)
            while command["status"] not in ("completed", "failed"):
                time.sleep(5)
                command = http("GET", f"{sonarr}/command/{command['id']}", headers=key)
            print(f"  S{season:02d}: {command['status']} ({command.get('message') or 'no message'})")
    finally:
        for folder in staged:
            for link in folder.iterdir():
                if link.is_symlink():
                    link.unlink()
            folder.rmdir()

    # Sonarr's own Jellyfin notification doesn't cover manual imports; without a scan Jellyfin
    # keeps the replaced files' paths and playback fails.
    http("POST", f"http://{container_ip('jellyfin')}:8096/Library/Refresh",
         headers={"Authorization": f'MediaBrowser Token="{env["JELLYFIN_API_KEY"]}"'})
    print("Jellyfin: library scan started.")


if __name__ == "__main__":
    main()
