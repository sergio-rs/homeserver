#!/usr/bin/env python3
"""Delete the debrid torrents nothing in the library uses: `make debrid-cleanup` lists them (a dry run),
`make debrid-cleanup DELETE=1` deletes them.

Unused means no link under LIBRARY_DIR (downloads included) points into the torrent's folder in the
debrid mount (DEBRID_MOUNT/__all__): replaced packs, swaps, grabs Sonarr/Radarr rejected. They add
up (1,725 of 3,589 on one server). Each one is a torrent Decypharr lists and refreshes every ten minutes.

Only exact matches are deleted: a TorBox or Real-Debrid torrent whose name is an unused folder. Kept:
one sharing its hash with a used torrent, one in a Sonarr/Radarr queue, one added in the last three days
(still being imported), and folders whose name matches no torrent on either account (listed, never
guessed at). Each torrent is deleted on its debrid; Decypharr's own entry for it, if it has one, goes too.
"""
import argparse
import functools
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECENT = 3 * 86400
UA = "homeserver-debrid-cleanup"


def load_env(path=ROOT / ".env"):
    env = {}
    for line in path.read_text().splitlines():
        match = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
        if match:
            env[match.group(1)] = match.group(2).strip().strip("\"'")
    return env


def used_folders(library, mount, walk=os.walk, readlink=os.readlink):
    """Folders in the mount's __all__ that some library link points into."""
    prefix = mount.rstrip("/") + "/__all__/"
    used = set()
    for root, folders, names in walk(library):
        for name in names + folders:
            try:
                target = readlink(os.path.join(root, name))
            except OSError:
                continue
            if target.startswith(prefix):
                used.add(target[len(prefix):].split("/", 1)[0])
    return used


def added(text):
    """A provider's ISO date as a Unix time (0 when missing)."""
    if not text:
        return 0
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()


def names_of(t, managed, folders, size_of=None, shown=None):
    """The mount folders that can be this torrent: its name on the account, without a file extension
    (Real-Debrid's single-file names end in .avi/.mkv), its files' top folder (TorBox names some
    torrents by their hash), its names in Decypharr, and a folder that starts with a cut-short
    account name when the sizes are equal too."""
    name = t["name"]
    names = ({name, os.path.splitext(name)[0]} | set(t.get("folders", ())) | managed.get(t["hash"].lower(), set())
             | (shown or {}).get(t["hash"].lower(), set()))
    names &= folders
    if not names and size_of and len(name) >= 30:
        names = {f for f in folders if f.startswith(name) and size_of(f) == t.get("size")}
    return names


def plan(folders, used, torbox, realdebrid, managed, queued, now, size_of=None, shown=None):
    """(deletions, kept) for the mount's folders and both accounts' torrents.

    torbox/realdebrid: [{"id", "name", "hash", "added", "size", optional "folders"}]; managed: {hash: {its
    names in Decypharr's queue}}; queued: hashes in a Sonarr/Radarr queue; size_of(folder): its size in
    bytes; shown: {hash: {its folders in the mount}} (decypharr_folders), the exact match.
    Decypharr can show one torrent twice, under the name it was added with and under the debrid's (often
    shortened) one (deleting it through the unused folder deletes the used one's files too), so
    a torrent with any used folder, or the size of one, is kept (names_of). deletions: [{"provider", "id", "name", "hash",
    "size", "decypharr"}]; kept: {"recent": [...], "unmatched": [folder names]}."""
    folders, used = set(folders), set(used)
    unused = folders - used
    accounts = [("TorBox", t, names_of(t, managed, folders, size_of, shown)) for t in torbox] + \
               [("Real-Debrid", t, names_of(t, managed, folders, size_of, shown)) for t in realdebrid]
    # A torrent the size of a used folder may be that folder under another name (Real-Debrid
    # lists some under a name that matches no used folder), so it stays.
    used_sizes = {size_of(f) for f in used} if size_of else set()
    keep = ({t["hash"].lower() for _, t, names in accounts if names & used or (t.get("size") or 0) in used_sizes}
            | {h.lower() for h in queued} | {h for h, names in managed.items() if names & used}
            | {h for h, names in (shown or {}).items() if names & used})
    deletions, recent, matched = [], [], set()
    for provider, t, names in accounts:
        names &= unused
        if not names:
            continue
        matched |= names
        if t["hash"].lower() in keep:
            continue
        if now - t["added"] < RECENT:
            recent.append(t["name"])
            continue
        deletions.append({"provider": provider, "id": t["id"], "name": t["name"], "hash": t["hash"].lower(),
                          "size": t.get("size") or 0, "decypharr": t["hash"].lower() in managed})
    return deletions, {"recent": sorted(set(recent)), "unmatched": sorted(unused - matched)}


def request(url, key=None, data=None, method=None, timeout=60):
    headers = {"User-Agent": UA}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if data is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers, method=method),
                                timeout=timeout) as response:
        body = response.read()
    return json.loads(body) if body else None


def torbox_list(key):
    found, offset = [], 0
    while True:
        page = request(f"https://api.torbox.app/v1/api/torrents/mylist?bypass_cache=true&limit=1000&offset={offset}",
                       key)["data"] or []
        found += [{"id": t["id"], "name": t["name"], "hash": t["hash"], "added": added(t.get("created_at")),
                   "size": t.get("size"), "ready": bool(t.get("download_finished") and t.get("download_present")),
                   "folders": folders_of(t.get("files") or []),
                   "files": {os.path.basename(f.get("name", "")) for f in t.get("files") or []}} for t in page]
        offset += len(page)
        if len(page) < 1000:
            return found


def folders_of(files):
    """A TorBox torrent's possible mount folders from its files ("Folder/file.mkv", or a lone file)."""
    tops = {f.get("name", "").split("/")[0] for f in files} - {""}
    return tops | {os.path.splitext(top)[0] for top in tops}


def folder_size(path):
    return sum(os.stat(os.path.join(root, f)).st_size for root, _, files in os.walk(path) for f in files)


def realdebrid_list(key):
    found, page = [], 1
    while True:
        items = request(f"https://api.real-debrid.com/rest/1.0/torrents?limit=2500&page={page}", key) or []
        found += [{"id": t["id"], "name": t["filename"], "hash": t["hash"], "added": added(t.get("added")),
                   "size": t.get("bytes"), "ready": t.get("status") == "downloaded"} for t in items]
        page += 1
        if len(items) < 2500:
            return found


def container_ip(name):
    out = subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", name],
                         capture_output=True, text=True, check=True).stdout.split()
    return out[0]


def decypharr_folders(base, token):
    """{hash: {folder names}} for every folder in the mount, from Decypharr's file browser (50 a page).
    Its torrents API only lists its queue (about a quarter of the folders)."""
    found, page = {}, 1
    while True:
        data = request(f"{base}/api/browse/__all__?page={page}", token)
        for entry in data.get("entries") or []:
            if entry.get("info_hash"):
                found.setdefault(entry["info_hash"].lower(), set()).add(entry["name"])
        if page >= data.get("total_pages", 0):
            return found
        page += 1


def decypharr_torrents(base, token):
    """{hash: {name, original filename}} for the torrents Decypharr added."""
    found, page = {}, 1
    while True:
        data = request(f"{base}/api/torrents?page={page}&limit=100", token)
        for t in data.get("torrents") or []:
            found.setdefault(t["info_hash"].lower(), set()).update(
                n for n in (t.get("name"), t.get("original_filename")) if n)
        if not data.get("has_next"):
            return found
        page += 1


def queued_hashes(env):
    hashes = set()
    for kind, port in (("sonarr", 8989), ("radarr", 7878)):
        key = env.get(f"{kind.upper()}_API_KEY")
        if not key:
            continue
        request_ = urllib.request.Request(f"http://{container_ip(kind)}:{port}/api/v3/queue?pageSize=1000",
                                          headers={"X-Api-Key": key})
        with urllib.request.urlopen(request_, timeout=60) as response:
            hashes |= {r["downloadId"].lower() for r in json.load(response)["records"] if r.get("downloadId")}
    return hashes


def delete(item, env, decypharr, token):
    if item["provider"] == "TorBox":
        request("https://api.torbox.app/v1/api/torrents/controltorrent", env["TORBOX_API_KEY"],
                {"torrent_id": item["id"], "operation": "delete"}, "POST")
    else:
        request(f"https://api.real-debrid.com/rest/1.0/torrents/delete/{item['id']}", env["REAL_DEBRID_API_KEY"],
                method="DELETE")
    if item["decypharr"]:  # its entry only: the torrent itself is gone already
        request(f"{decypharr}/api/torrents?hashes={item['hash']}&removeFromDebrid=false", token, method="DELETE")


def size(n):
    return f"{n / 2**40:.1f} TB" if n >= 2**40 else f"{n / 2**30:.0f} GB"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--delete", action="store_true", help="delete them (otherwise only list)")
    parser.add_argument("--all", action="store_true", help="list every name, not the first 25")
    args = parser.parse_args()
    env = load_env()
    library, mount = env.get("LIBRARY_DIR", "/srv/library"), env.get("DEBRID_MOUNT", "/srv/debrid")
    token = json.loads((Path(env["APPDATA_DIR"]) / "decypharr/auth.json").read_text())["api_token"]
    decypharr = f"http://{container_ip('decypharr')}:8282"
    folders = os.listdir(f"{mount}/__all__")
    used = used_folders(library, mount)
    managed = decypharr_torrents(decypharr, token)
    deletions, kept = plan(folders, used, torbox_list(env["TORBOX_API_KEY"]), realdebrid_list(env["REAL_DEBRID_API_KEY"]),
                           managed, queued_hashes(env), time.time(), shown=decypharr_folders(decypharr, token),
                           size_of=functools.lru_cache(None)(lambda f: folder_size(f"{mount}/__all__/{f}")))
    print(f"{len(folders)} torrents in the mount, {len(used)} used by the library.")
    for provider in ("TorBox", "Real-Debrid"):
        mine = [d for d in deletions if d["provider"] == provider]
        print(f"{provider}: {len(mine)} unused to delete ({size(sum(d['size'] for d in mine))}).")
    print(f"Kept: {len(kept['recent'])} added in the last three days, {len(kept['unmatched'])} whose name matches "
          "no torrent on either account.")
    shown = deletions if args.all else deletions[:25]
    for d in shown:
        print(f"  {d['provider']}: {d['name']}")
    if len(shown) < len(deletions):
        print(f"  … and {len(deletions) - len(shown)} more (--all lists them)")
    if not args.delete:
        print("Nothing deleted. make debrid-cleanup DELETE=1 deletes these.")
        return
    failed = 0
    for n, item in enumerate(deletions, 1):
        try:
            delete(item, env, decypharr, token)
        except (OSError, urllib.error.HTTPError) as error:
            failed += 1
            print(f"  not deleted: {item['provider']} {item['name']} ({error})", file=sys.stderr)
        if n % 50 == 0:
            print(f"  {n} of {len(deletions)}", flush=True)
        time.sleep(0.4)  # both APIs limit requests per minute
    print(f"Deleted {len(deletions) - failed} of {len(deletions)}. Decypharr drops them from the mount at its next "
          "refresh (ten minutes; up to an hour for torrents it added itself).")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
