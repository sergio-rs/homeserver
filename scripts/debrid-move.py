#!/usr/bin/env python3
"""Move to another TorBox account and take the library's torrents along: `make torbox-move` asks for the new
account's API key and says what would move (a dry run), `make torbox-move MOVE=1` moves it.

TorBox never changes an account's email, so a new address means a new account, and with only its key in .env
every title that plays from the old one would stop opening. This adds the torrents the library uses (and those in a
Sonarr/Radarr queue) to the new account, only the ones TorBox still has cached: nothing is downloaded. Decypharr knows
a torrent by its hash, so its folder, and the library's links into it, stay the same.

The key in .env changes only when everything the library needs is in the new account or on Real-Debrid
(--leave-missing changes it anyway). The old account is only read. Stopped halfway, run it again: it goes on from there.
"""
import argparse
import getpass
import json
import os
import re
import runpy
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = "https://api.torbox.app/v1/api"
KEY = r"[A-Za-z0-9-]{32,64}"
PACE = 0.5  # seconds between torrents: TorBox allows 300 requests a minute
PLANS = {0: "free", 1: "Essential", 2: "Pro", 3: "Standard"}
debrid = runpy.run_path(str(ROOT / "scripts/debrid-cleanup.py"))
request = debrid["request"]


class Stop(Exception):
    """TorBox takes no more torrents for now (a limit of the plan, or the key)."""


def plan(torbox, used, queued, managed, shown, there, cached, elsewhere):
    """What the library needs from the old account: {"there", "move", "elsewhere", "missing",
    "broken"}, lists of torrents. Broken: the old account can't play it either, so nothing is lost.

    torbox: the old account's torrents; used: {mount folder: linked file names} (links); queued: hashes in a queue;
    managed/shown: Decypharr's names by hash; there: hashes ready in the new account; cached: hashes TorBox has cached;
    elsewhere: hashes ready on Real-Debrid. A hash the old account has twice counts once.
    A folder no torrent's name matches goes to the torrents with its files: the names can be quite different."""
    out, seen = {"there": [], "move": [], "elsewhere": [], "missing": [], "broken": []}, set()
    folders = set(used)
    named = [debrid["names_of"](t, managed, folders, shown=shown) for t in torbox]
    unnamed = set().union(*(used[f] for f in folders.difference(*named)))
    for t, names in zip(torbox, named):
        key = t["hash"].lower()
        if key in seen or not (key in queued or names or unnamed & t.get("files", set())):
            continue
        seen.add(key)
        out["there" if key in there else "move" if key in cached else "elsewhere" if key in elsewhere
            else "missing" if t.get("ready") else "broken"].append(t)
    return out


def links(library, mount, readlink=os.readlink):
    """{mount folder: names of the files in it the library links to}. Anything it can't read stops the move: its
    links would count as not used."""
    def fail(error):
        raise error
    prefix, found = mount.rstrip("/") + "/__all__/", {}
    for root, folders, names in os.walk(library, onerror=fail):
        for path in (os.path.join(root, name) for name in names + folders):
            target = readlink(path) if os.path.islink(path) else ""
            if target.startswith(prefix):
                folder, _, name = target[len(prefix):].partition("/")
                found.setdefault(folder, set()).add(os.path.basename(name))
    return found


def covers(info, wanted):
    """Whether a Real-Debrid torrent has every wanted file: it can hold only some of a pack's."""
    return wanted <= {os.path.basename(f["path"]) for f in info.get("files") or [] if f.get("selected")}


def ready(torrents):
    return {t["hash"].lower() for t in torrents if t["ready"]}


def account(key, now=None):
    """The account behind a key, or SystemExit when it can't take torrents."""
    try:
        user = request(f"{API}/user/me", key)["data"]
    except urllib.error.HTTPError as error:
        sys.exit(f"TorBox refuses that key ({error.code}).")
    until = debrid["added"](user.get("premium_expires_at"))
    if not user.get("plan") or until <= (now or time.time()):
        sys.exit("That account has no paid plan running: subscribe at https://torbox.app/subscription first.")
    return user


def cached_hashes(hashes, key):
    found = set()
    for n in range(0, len(hashes), 80):
        found |= {t["hash"].lower() for t in request(
            f"{API}/torrents/checkcached?format=list&hash={','.join(hashes[n:n + 80])}", key).get("data") or []}
    return found


def form(fields):
    """A multipart/form-data body, the only kind TorBox takes here."""
    mark = uuid.uuid4().hex
    parts = "".join(f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in fields.items())
    return f"{parts}--{mark}--\r\n".encode(), f"multipart/form-data; boundary={mark}"


def add(t, key, send=urllib.request.urlopen, sleep=time.sleep):
    """Add a cached torrent to the account behind key. Returns whether it is there now."""
    magnet = f"magnet:?xt=urn:btih:{t['hash'].lower()}&dn={urllib.parse.quote(t['name'])}"
    body, kind = form({"magnet": magnet, "add_only_if_cached": "true", "allow_zip": "false"})
    for _ in range(4):
        try:
            with send(urllib.request.Request(f"{API}/torrents/createtorrent", data=body, method="POST", headers={
                    "Authorization": f"Bearer {key}", "Content-Type": kind, "User-Agent": debrid["UA"]}),
                    timeout=60) as response:
                return bool(json.load(response).get("success"))
        except urllib.error.HTTPError as error:
            try:
                why = json.load(error).get("error") or ""
            except ValueError:
                why = ""
            if error.code == 429 and why in ("", "RATE_LIMIT_EXCEEDED"):
                wait = int(error.headers.get("Retry-After") or 30)
                if wait > 600:
                    raise Stop(f"it asks to wait {wait // 60} minutes") from None
                sleep(wait)
            elif why == "DUPLICATE_ITEM":
                return True
            elif error.code in (401, 403) or "LIMIT" in why:
                raise Stop(why or str(error.code)) from None
            elif error.code < 500:
                return False
            else:
                sleep(5)
        except OSError:  # no answer: it may have been added, and adding it twice is harmless
            sleep(5)
    return False


def report(found):
    size = debrid["size"]
    total = lambda name: f"{len(found[name])} ({size(sum(t.get('size') or 0 for t in found[name]))})"
    print(f"In the new account already: {total('there')}. To move, all cached: {total('move')}.")
    if found["elsewhere"]:
        print(f"Not cached at TorBox any more, but on your Real-Debrid too: {total('elsewhere')}.")
    if found["missing"]:
        print(f"Would be lost, neither cached nor on Real-Debrid: {total('missing')}.")
        for t in found["missing"][:25]:
            print(f"  {t['name']}")
    if found["broken"]:
        print(f"Not playing from the old account either: {total('broken')}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--move", action="store_true", help="move them (otherwise only say what would move)")
    parser.add_argument("--limit", type=int, help="move only this many, as a trial, and leave the key in .env alone")
    parser.add_argument("--leave-missing", action="store_true", help="change the key even if some would be lost")
    args = parser.parse_args()
    env = debrid["load_env"]()
    old = env.get("TORBOX_API_KEY") or sys.exit("No TorBox key in .env: nothing to move. make torbox-key adds one.")
    new = (getpass.getpass("The new account's TorBox API key (https://torbox.app/settings): ") if sys.stdin.isatty()
           else sys.stdin.readline()).strip()
    if not new or new == old:
        sys.exit("That is the key .env has already." if new else "No key given.")
    if not re.fullmatch(KEY, new):
        sys.exit(f"That doesn't look like a TorBox key ({len(new)} characters).")
    user = account(new)
    try:
        same = request(f"{API}/user/me", old)["data"]["id"] == user["id"]
    except urllib.error.HTTPError as error:
        sys.exit(f"TorBox refuses the old account's key ({error.code}), so its torrents can't be read.")
    if same:
        sys.exit("Both keys are for the same account. make torbox-key changes the key alone.")
    until = datetime.fromtimestamp(debrid["added"](user["premium_expires_at"]), timezone.utc).astimezone()
    print(f"New account: {PLANS.get(user['plan'], user['plan'])} plan, until {until:%d/%m/%Y}.")

    config = json.loads((Path(env["APPDATA_DIR"]) / "decypharr/config.json").read_text())
    if old not in [d.get("api_key") for d in config.get("debrids") or [] if d.get("provider") == "torbox"]:
        sys.exit("Decypharr plays from another TorBox key than .env's: run ./homeserver setup automation first.")
    token = json.loads((Path(env["APPDATA_DIR"]) / "decypharr/auth.json").read_text())["api_token"]
    decypharr = f"http://{debrid['container_ip']('decypharr')}:8282"
    library, mount = env.get("LIBRARY_DIR", "/srv/library"), env.get("DEBRID_MOUNT", "/srv/debrid")
    real = env.get("REAL_DEBRID_API_KEY")

    def look():
        """Where everything stands now: asked again each time, as the library changes during a long move."""
        used = links(library, mount)
        if not used:
            sys.exit(f"No link in {library} points into {mount}: is the library's disk mounted?")
        torbox = debrid["torbox_list"](old)
        managed, shown = debrid["decypharr_torrents"](decypharr, token), debrid["decypharr_folders"](decypharr, token)
        copies = {t["hash"].lower(): t for t in debrid["realdebrid_list"](real) if t["ready"]} if real else {}
        found = plan(torbox, used, debrid["queued_hashes"](env), managed, shown,
                     ready(debrid["torbox_list"](new)), cached_hashes(sorted({t["hash"].lower() for t in torbox}), old),
                     set(copies))
        for t in found["elsewhere"][:]:
            names = debrid["names_of"](t, managed, set(used), shown=shown)
            wanted = set().union(*(used[f] for f in names)) or t["files"] & set().union(*used.values())
            copy = copies[t["hash"].lower()]["id"]
            if t["ready"] and not covers(request(f"https://api.real-debrid.com/rest/1.0/torrents/info/{copy}", real), wanted):
                found["elsewhere"].remove(t)
                found["missing"].append(t)
        return found

    found = look()
    report(found)
    if not args.move:
        print("Nothing changed. make torbox-move MOVE=1 moves them.")
        return

    todo = found["move"][:args.limit]
    for n, t in enumerate(todo, 1):
        try:
            if not add(t, new):
                print(f"  not added: {t['name']}", file=sys.stderr)
        except Stop as error:
            sys.exit(f"TorBox stopped at {n - 1} of {len(todo)} ({error}). .env keeps the old key. Run this again "
                     "later: it goes on from there.")
        if n % 50 == 0:
            print(f"  {n} of {len(todo)}", flush=True)
        time.sleep(PACE)
    for _ in range(10):  # TorBox checks a new torrent for a moment before it's ready
        if ready(debrid["torbox_list"](new)) >= {t["hash"].lower() for t in todo}:
            break
        time.sleep(15)
    found = look()  # what the new account has ready, not what was asked for
    report(found)
    if args.limit is not None:
        print("A trial: .env keeps the old key.")
        return
    left = found["move"] + found["missing"]
    if left and not args.leave_missing:
        sys.exit(f"{len(left)} would stop playing, so .env keeps the old key. Run this again, or with --leave-missing "
                 "to change it anyway: Sonarr and Radarr then look for other releases of those.")
    subprocess.run([str(ROOT / "homeserver"), "env", "set", "TORBOX_API_KEY", "-"], input=new, text=True, check=True,
                   stdout=subprocess.DEVNULL)
    print("The new key is in .env. Now ./homeserver up, then ./homeserver setup automation: playback stops for about "
          "a minute. Keep the old account until you have played a few titles.")


if __name__ == "__main__":
    main()
