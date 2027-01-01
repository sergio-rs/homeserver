#!/usr/bin/env python3
"""Give a friend the accounts you approved, and take them away again. See docs/runbook.md "Friends".

    scripts/friends.py apply     do what the friends page (services/friends) was told; the timer runs it
    scripts/friends.py list      who has what

The pages hold no app's key. This runs on the host as the repo's owner: it reads what they left in
APPDATA_DIR/friends, makes the Jellyfin, Seerr and Kavita accounts, and leaves the friend's steps and
passwords for their page, locked with their link's code, where they show for a week.

accounts/<id>.json is the record it goes by, in no container's reach. An account is written there before
it is made, and counts only once it is complete: one cut half way is found, removed and made again. It
only ever touches accounts it made itself.
"""
import fcntl
import json
import os
import re
import runpy
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
viewer = runpy.run_path(str(ROOT / "scripts/jellyfin-user.py"))
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
page = runpy.run_path(str(ROOT / "services/friends/app.py"))
SHARES = {"films": "FRIENDS_INVITE_JELLYFIN", "requests": "FRIENDS_INVITE_REQUESTS", "books": "FRIENDS_INVITE_KAVITA"}
NAMES = {"films": "films and series", "requests": "requests", "books": "books and manga"}
SHOW_DAYS = 7
REQUEST, AUTO_APPROVE = 32, 128  # Seerr's permissions


def share_link(value):
    """A Tailscale share invite, the only link a friend is sent to accept."""
    return value if re.fullmatch(r"https://login\.tailscale\.com/(admin/)?(invite|share)/[\w-]+(\?\S*)?", value or "") else ""


def books_page(env):
    """Your own page over the books, if you have one: its machine in the tailnet and that machine's invite."""
    machine, invite = (env.get("FRIENDS_BOOKS_PAGE") or "").strip().lower(), share_link(env.get("FRIENDS_INVITE_BOOKS_PAGE"))
    return {"machine": machine, "invite": invite} if re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", machine) and invite else None


def books_door(env):
    """That page's address on the internet, if you have put it there: a friend needs no Tailscale for it."""
    door = re.fullmatch(r"(https://(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*(?::(\d{1,5}))?)/?", (env.get("FRIENDS_BOOKS_DOOR") or "").strip().lower())
    return door[1] if door and 0 < int(door[2] or 443) < 65536 else ""


def books_way(env):
    """What the link of a friend with books was written from: when it changes, the link is written again."""
    door = books_door(env)
    return {"door": door, "invite": share_link(env.get(SHARES["books"]))} if door else books_page(env)


def offered(env):
    """What a friend has a way into: a machine's invite, or for the books your page on the internet."""
    return [s for s in SHARES if share_link(env.get(SHARES[s])) or s == "books" and books_door(env)]


class Refused(RuntimeError):
    def __init__(self, text, code):
        super().__init__(text)
        self.code = code


def call(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:
            raw = reply.read()
    except urllib.error.HTTPError as error:
        # Never the body or the query: an answer of Kavita's can hold the confirmation token.
        raise Refused(f"{method} {urllib.parse.urlsplit(url).path} answered {error.code}", error.code) from None
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return raw.decode(errors="replace")


class Films:
    """Jellyfin: a user that can only watch, as scripts/jellyfin-user.py makes them."""

    def __init__(self, env, url=None):
        self.env, self.url = env, url or f"http://{viewer['container_ip']('jellyfin')}:8096"
        self.jf = viewer["Jellyfin"](self.url, env["JELLYFIN_API_KEY"])

    def users(self):
        return self.jf.call("GET", "/Users")

    def taken(self, person):
        return any(u["Name"].lower() == person["user"].lower() for u in self.users())

    def find(self, person, password):
        """The account of a creation whose answer never came: it has the name and opens with the password."""
        made = next((u for u in self.users() if u["Name"].lower() == person["user"].lower()), None)
        if not made:
            return None
        client = 'MediaBrowser Client="homeserver", Device="friends", DeviceId="friends", Version="1"'
        try:
            call("POST", f"{self.url}/Users/AuthenticateByName", {"Username": made["Name"], "Pw": password}, {"Authorization": client})
        except Refused as error:
            if error.code not in (401, 403):
                raise
            raise RuntimeError(f"Jellyfin has a user {made['Name']} that may not be this friend's: rename or delete it there") from None
        return made["Id"]

    def add(self, person, password, note):
        folders = {f["Name"]: f["ItemId"] for f in self.jf.call("GET", "/Library/VirtualFolders")}
        wanted = chosen(self.env, "FRIENDS_JELLYFIN_LIBRARIES", folders)
        made = self.jf.call("POST", "/Users/New", {"Name": person["user"], "Password": password})
        note(made["Id"])
        self.jf.call("POST", f"/Users/{made['Id']}/Policy", viewer["viewer_policy"](made["Policy"], [folders[n] for n in wanted], 2))
        prefs = viewer["media_init"]["playback_prefs"](viewer["media_init"]["language"](self.env))
        self.jf.call("POST", f"/Users/Configuration?userId={made['Id']}", {**made["Configuration"], **prefs})

    def remove(self, id):
        if any(u["Id"] == id for u in self.users()):
            self.jf.call("DELETE", f"/Users/{id}")


class Requests:
    """Seerr: the same person, signing in with their Jellyfin account, with a weekly limit."""

    def __init__(self, env, url=None):
        self.env, self.headers = env, {"X-Api-Key": env["SEERR_API_KEY"]}
        self.url = (url or f"http://{viewer['container_ip']('seerr')}:5055") + "/api/v1"

    def close(self):
        """Seerr makes an account, with leave to ask for titles, for any Jellyfin user who signs in. Off, or
        a friend you gave only films would get it with another friend's link."""
        if call("GET", f"{self.url}/settings/main", headers=self.headers).get("newPlexLogin"):  # its name for Jellyfin too
            call("POST", f"{self.url}/settings/main", {"newPlexLogin": False}, self.headers)

    def users(self):
        return call("GET", f"{self.url}/user?take=1000", headers=self.headers)["results"]

    def taken(self, person):
        """You imported them yourself: that account is yours to keep or delete."""
        return self.find(person) is not None

    def find(self, person, password=None):
        """Whoever signs in with the Jellyfin account made here is this friend."""
        films = person["films"].replace("-", "")
        return next((u["id"] for u in self.users() if (u.get("jellyfinUserId") or "").replace("-", "") == films), None)

    def add(self, person, password, note):
        films, seasons = weekly(self.env.get("FRIENDS_REQUESTS_PER_WEEK"))
        call("POST", f"{self.url}/user/import-from-jellyfin", {"jellyfinUserIds": [person["films"]]}, self.headers)
        id = self.find(person)
        if id is None:
            raise RuntimeError("Seerr didn't take the new Jellyfin user")
        note(id)
        settings = call("GET", f"{self.url}/user/{id}/settings/main", headers=self.headers)
        call("POST", f"{self.url}/user/{id}/settings/main", {
            **settings, "movieQuotaLimit": films, "movieQuotaDays": 7, "tvQuotaLimit": seasons, "tvQuotaDays": 7}, self.headers)
        call("POST", f"{self.url}/user/{id}/settings/permissions", {"permissions": REQUEST | AUTO_APPROVE}, self.headers)

    def remove(self, id):
        if any(u["id"] == id for u in self.users()):
            call("DELETE", f"{self.url}/user/{id}", headers=self.headers)


class Books:
    """Kavita: an invite, confirmed here, so the friend finds the account ready."""

    def __init__(self, env, url=None):
        self.env, self.headers = env, {"x-api-key": env["KAVITA_API_KEY"]}
        self.url = (url or f"http://{viewer['container_ip']('kavita')}:5000") + "/api"

    def users(self):
        return call("GET", f"{self.url}/Users?includePending=true", headers=self.headers)

    def taken(self, person):
        return any((u.get("username") or "").lower() == person["user"].lower() for u in self.users())

    def find(self, person, password=None):
        return next((u["id"] for u in self.users() if (u.get("email") or "").lower() == address(person)), None)

    def add(self, person, password, note):
        folders = {f["name"]: f["id"] for f in call("GET", f"{self.url}/Library/libraries", headers=self.headers)}
        wanted = chosen(self.env, "FRIENDS_KAVITA_LIBRARIES", folders)
        invite = call("POST", f"{self.url}/Account/invite", {
            "email": address(person), "roles": ["Login", "Download", "Bookmark"], "libraries": [folders[n] for n in wanted],
            "ageRestriction": {"ageRating": -1, "includeUnknowns": True}}, self.headers)
        note(self.find(person))
        token = urllib.parse.parse_qs(urllib.parse.urlsplit(invite["emailLink"]).query)["token"][0]
        call("POST", f"{self.url}/Account/confirm-email", {"email": address(person), "username": person["user"], "password": password, "token": token})

    def remove(self, id):
        if any(u["id"] == id for u in self.users()):
            call("DELETE", f"{self.url}/Users/delete-user?userId={id}", headers=self.headers)


def address(person):
    """Kavita wants one. This can't exist (RFC 2606), so no mail is sent to anyone, and it is this friend's
    alone, so it says which account is theirs."""
    return f"{person['id']}@friends.invalid"


def chosen(env, key, folders):
    """The libraries a friend sees: the ones the setting names, or all."""
    wanted = [n.strip() for n in (env.get(key) or "").split(",") if n.strip()] or sorted(folders)
    unknown = [n for n in wanted if n not in folders]
    if unknown:
        raise RuntimeError(f"{key} names a library that isn't there: {', '.join(unknown)}")
    return wanted


def weekly(value):
    """FRIENDS_REQUESTS_PER_WEEK, "films,seasons"."""
    found = re.fullmatch(r"\s*(\d{1,3})\s*,\s*(\d{1,3})\s*", value or "2,1")
    limits = tuple(map(int, found.groups())) if found else (0, 0)
    if 0 in limits:  # Seerr reads 0 as no limit
        raise RuntimeError('FRIENDS_REQUESTS_PER_WEEK takes two numbers from 1 up, films and seasons: "2,1"')
    return limits


class Friends:
    def __init__(self, data, env, apps=None, send=ntfy["send"], now=time.time):
        self.data, self.env, self.send, self.now = Path(data), env, send, now
        self.apps = apps or {"films": lambda: Films(env), "requests": lambda: Requests(env), "books": lambda: Books(env)}

    def read(self, folder, id):
        return page["load" if folder == "requests" else "trusted"](self.data / folder / f"{id}.json")

    def write(self, folder, id, value):
        path = self.data / folder / f"{id}.json"
        part = path.with_name(f".{id}.part")
        with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w") as file:
            file.write(json.dumps(value))
            file.flush()
            os.fsync(file.fileno())
        os.replace(part, path)

    def ids(self, folder):
        return sorted(p.stem for p in (self.data / folder).glob("*.json") if re.fullmatch(page["ID"], p.stem))

    def tell(self, title, body, priority=3):
        try:
            self.send(ntfy["message"](title, body, priority=priority, group="todo", tags=["wave"], click=ntfy["link"]("friends", env=self.env)))
            return True
        except Exception as error:  # a phone alert that fails never stops the accounts
            print(f"no phone alert: {error}", file=sys.stderr)
            return False

    def apply(self):
        """One friend's trouble is told and never keeps the others waiting."""
        with open(self.data / "accounts/.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            missing = [s for s in SHARES if s not in offered(self.env)]
            for folder in ("people", "results"):
                if (self.read(folder, "setup") or {}).get("missing") != missing:
                    self.write(folder, "setup", {"missing": missing})
            failed = False
            for id in self.ids("links"):
                try:
                    self.one(id)
                except Exception as error:
                    failed = True
                    print(f"{id}: {type(error).__name__}: {error}", file=sys.stderr)
        return not failed

    def one(self, id):
        link, account = self.read("links", id), self.read("accounts", id)
        if not link:
            return
        if not account:
            asked = page["asked"](self.read("requests", id))
            if not asked or not page["valid"](link, self.now()):
                return
            # From here on nothing the public page writes counts.
            account = {"id": id, "user": asked["user"], "asked": asked["services"], "services": {}, "state": "waiting"}
            self.save(account)
        if account["state"] == "waiting" and not account.get("told"):
            self.publish(link, account)
            what = ", ".join(NAMES[s] for s in account["asked"])
            account["told"] = self.tell(f"{link['label']} asks for access", f"As {account['user']}: {what}. Tap to answer.", 4)
            self.save(account)
        # An answer is taken under another name, so one you give meanwhile waits for its turn, and it goes
        # only when all of it is done. Your friend sees how the last one ended, never one you took back.
        taken, new = (self.data / "decisions" / f"{id}.{end}" for end in ("work", "json"))
        had, answered = account.get("shown", []), False
        while answered is False or new.exists():
            if answered or not taken.exists():
                try:
                    os.replace(new, taken)
                except FileNotFoundError:
                    break
            self.settle(account, [s for s in SHARES if s in page["trusted"](taken)["services"]])
            answered = True
        moved = account["services"].get("books", {}).get("done") and (account.get("front") != books_way(self.env) or account.get("shut") and "books" in offered(self.env))
        if answered or moved or any(s["done"] and not s["until"] or s["password"] and 0 < s["until"] <= self.now() for s in account["services"].values()):
            self.publish(link, account)
        if answered:
            self.report(link, account, had)
            taken.unlink()

    def save(self, account):
        """The record, and what your page may know of it."""
        self.write("accounts", account["id"], account)
        self.write("people", account["id"], {**{k: account[k] for k in ("user", "asked", "state", "error", "wanted") if k in account},
                                             "services": [s for s in SHARES if s in account["services"]]})

    def publish(self, link, account):
        """What the friend's link shows. A password's week starts here, and is saved after: cut in between,
        it starts again."""
        done = {s: account["services"][s] for s in SHARES if account["services"].get(s, {}).get("done")}
        for service in done.values():
            service["until"] = service["until"] or int(self.now()) + SHOW_DAYS * 86400
            if service["until"] <= self.now():
                service["password"] = None
        before, way = account.get("front") or {}, books_way(self.env) if "books" in done else None
        # The books' page went off the internet and nothing else leads to them: the link waits, and says nothing that can't be done.
        account["shut"] = "books" in done and "books" not in offered(self.env) and bool("door" in before or account.get("shut"))
        account["front"] = way
        open_ = {s: d for s, d in done.items() if s != "books" or not account["shut"]}
        result = {"state": "ready" if open_ else "working" if done else account["state"]}
        if open_:
            door = books_door(self.env) if "books" in done else ""
            invites = {s: share_link(self.env.get(SHARES[s])) for s in open_}
            result["box"] = page["seal"](link["code"], {
                "front": books_page(self.env) if "books" in open_ else None, "door": door,
                "user": account["user"], "services": list(open_), "invites": invites,
                "passwords": {s: d["password"] for s, d in open_.items() if d["password"] and not (s == "books" and door and not invites[s])},
                "until": {s: d["until"] for s, d in open_.items()}})
        self.write("results", account["id"], result)
        account["shown"] = list(done)
        self.save(account)

    def report(self, link, account, had):
        has = account["shown"]
        if account.get("error"):
            self.tell(f"{link['label']}'s access didn't work", f"{account['error']}. Tap to try again.", 4)
        elif has and not had:
            self.tell(f"{link['label']} has access", f"Their link now shows the steps. User {account['user']}: {', '.join(NAMES[s] for s in has)}.")
        elif had and not has:
            self.tell(f"{link['label']} no longer has access", "Their accounts are gone. To take the machines from their Tailscale too: "
                      "login.tailscale.com, Machines, Share on each one, and remove them.")

    def settle(self, account, wanted):
        """Brings one friend to exactly the services in wanted."""
        services = account["services"]
        account.pop("error", None)
        account.pop("wanted", None)
        account["state"] = "working"
        self.save(account)
        trouble = []
        # Away first: what you took, and what an earlier try left half made. Requests hang from films.
        for service in ("requests", "books", "films"):
            if service in services and (service not in wanted or not services[service]["done"]):
                try:
                    self.clear(account, service)
                except Exception as error:  # one that is down doesn't keep the others open
                    trouble.append(f"{NAMES[service]}: {error or type(error).__name__}")
        if not trouble:
            try:
                self.give(account, wanted)
            except Exception as error:
                trouble.append(str(error) or type(error).__name__)
        has = any(s["done"] for s in services.values())
        if trouble:
            account.update(error="; ".join(trouble)[:300], wanted=wanted)
        account["state"] = "ready" if has else "working" if trouble else "gone" if account.get("had") else "no"
        self.save(account)

    def person(self, account):
        return {"id": account["id"], "user": account["user"], "films": account["services"].get("films", {}).get("id")}

    def clear(self, account, service):
        made = account["services"][service]
        app, id = self.apps[service](), made.get("id")
        if id is None:  # the Jellyfin account it was made from may be gone already
            id = app.find({**self.person(account), **({"films": made["films"]} if service == "requests" else {})}, made["password"])
        if id is not None:
            app.remove(id)
        del account["services"][service]
        self.save(account)

    def give(self, account, wanted):
        services = account["services"]
        new = [s for s in wanted if s not in services]
        if "requests" in wanted and "films" not in wanted:
            raise RuntimeError("requests need films and series")
        for service in new:
            if service not in offered(self.env):
                raise RuntimeError(f"{SHARES[service]} has no Tailscale invite link")
        apps = {s: self.apps[s]() for s in new}
        if {"films", "requests"} & set(new) and self.env.get("SEERR_API_KEY"):
            (apps.get("requests") or self.apps["requests"]()).close()
        named = [apps[s] for s in new if s != "requests"]
        if not services and named:
            account["user"] = self.free(account, named)
        elif any(app.taken(self.person(account)) for app in named):
            raise RuntimeError(f"there is already a user called {account['user']}")
        password = viewer["password"]()
        for service in new:
            person = self.person(account)
            if service == "requests" and apps[service].taken(person):
                raise RuntimeError(f"{account['user']} already has an account in Seerr that this didn't make: delete it there first")
            if service == "books" and books_door(self.env):      # one they may never be shown, so it isn't the one for films
                password = viewer["password"]()
            made = services[service] = {"done": False, "until": 0, "password": None if service == "requests" else password}
            if service == "requests":
                made["films"] = person["films"]
            self.save(account)  # before it is made: whatever is cut off can be found

            def note(id, made=made):
                made["id"] = id
                self.save(account)
            apps[service].add(person, password, note)
            made["done"] = account["had"] = True
            self.save(account)

    def free(self, account, apps):
        """The user name asked for, or with a number if somebody has it: an account that exists is never touched."""
        user = account["user"]
        for name in [user, *(f"{user[:18]}{n}" for n in range(2, 30))]:
            if not any(app.taken({**self.person(account), "user": name}) for app in apps):
                return name
        raise RuntimeError(f"no free user name like {user}")

    def table(self):
        for id in self.ids("accounts"):
            account = self.read("accounts", id)
            has = ", ".join(NAMES[s] for s in SHARES if s in account["services"]) or "-"
            print(f"{(self.read('links', id) or {}).get('label', '?')}  ({account['user']})  {account['state']}  {has}  {account.get('error', '')}".rstrip())


def main():
    if sys.argv[1:] not in (["apply"], ["list"]):
        sys.exit(__doc__.split("\n\n")[1])
    env = viewer["load_env"]()
    data = Path(env.get("APPDATA_DIR") or "/srv/appdata") / "friends"
    if not (data / "accounts").is_dir():
        return  # the module isn't on
    friends = Friends(data, env)
    if sys.argv[1] == "list":
        friends.table()
    elif not friends.apply():
        sys.exit(1)


if __name__ == "__main__":
    main()
