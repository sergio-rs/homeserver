"""Watch TorBox and Real-Debrid, the two places nearly everything in the library plays from.

Every 5 minutes, for each provider with an API key:

- Its status page (both are Better Stack pages): the phone hears when the state changes (urgent
  when it's down, normal for maintenance or trouble, quiet when it's back), and once about each
  planned maintenance window before it starts, in local time.
- A read of 3 library files it holds, through the debrid mount: it counts as down when none of
  them read on two checks in a row, which the status page may not admit to (a provider's
  trouble can begin hours before the maintenance window it announces).
- How much of the library it holds, from Decypharr's provider folders (names only, no reads),
  so each message says what stops playing.
- Once a day, when its subscription ends: a warning a week before, and again the day before.

While a provider is down, arr-recovery stops blocklisting downloads as unreadable and holds the
weekly read check: every file on that provider fails to read then, through no fault of its own.
"""
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PROVIDERS = {
    "TorBox": {"key": "TORBOX_API_KEY", "status": "https://status.torbox.app/index.json",
               "page": "https://status.torbox.app", "account": "https://api.torbox.app/v1/api/user/me",
               "renew": "https://torbox.app/subscription"},
    "Real-Debrid": {"key": "REAL_DEBRID_API_KEY", "status": "https://status.real-debrid.com/en/index.json",
                    "page": "https://status.real-debrid.com", "account": "https://api.real-debrid.com/rest/1.0/user",
                    "renew": "https://real-debrid.com/premium"},
}
# Better Stack's aggregate states. Down ones stop playback, so they pause the unreadable cleanup.
DOWN_STATES = ("downtime", "maintenance")
WORDS = {"operational": "is back", "degraded": "is having trouble", "downtime": "is down",
         "maintenance": "is in maintenance"}


def duration(seconds):
    """"2 min", "3 h 20 min", "2 days"."""
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 48 * 60:
        h, m = divmod(minutes, 60)
        return f"{h} h {m} min" if m else f"{h} h"
    return f"{round(minutes / 1440)} days"


def get_json(url, key=None, timeout=20):
    headers = {"Accept": "application/json", "User-Agent": "homeserver-arr-recovery"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as response:
        return json.load(response)


def parse_time(value):
    """Seconds since the epoch from an ISO 8601 time (Z or an offset), None when absent."""
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def local_time(t, now=None):
    """"Sun 26 Oct 9 am" in the server's time zone (TZ), without the day when it's today."""
    try:
        zone = ZoneInfo(os.environ.get("TZ") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        zone = timezone.utc
    when = datetime.fromtimestamp(t, zone)
    hour = f"{when.hour % 12 or 12}{f':{when:%M}' if when.minute else ''} {'am' if when.hour < 12 else 'pm'}"
    if now is not None and when.date() == datetime.fromtimestamp(now, zone).date():
        return hour
    return f"{when:%a} {when.day} {when:%b} {hour}"


def page_status(page):
    """The page's state, and its maintenance reports: (state, [{id, title, starts, ends, state}])."""
    data = page.get("data") or {}
    state = (data.get("attributes") or {}).get("aggregate_state") or "operational"
    reports = []
    for item in page.get("included") or []:
        attrs = item.get("attributes") or {}
        if item.get("type") != "status_report" or attrs.get("report_type") != "maintenance":
            continue
        reports.append({"id": str(item.get("id")), "title": attrs.get("title") or "Maintenance",
                        "starts": parse_time(attrs.get("starts_at")), "ends": parse_time(attrs.get("ends_at")),
                        "state": attrs.get("aggregate_state")})
    return state, reports


def library_shares(library, mount, listdir=os.listdir, walk=os.walk, readlink=os.readlink):
    """Files of the library on each provider, from the torrent folders Decypharr lists for it.

    Returns ({provider: [paths]}, total files). Library entries are symlinks into
    <mount>/__all__/<torrent>/...; a provider folder lists the same torrent names."""
    torrents = {}
    for provider in PROVIDERS:
        try:
            for name in listdir(os.path.join(mount, provider)):
                torrents.setdefault(name, provider)
        except OSError:
            pass
    held, total = {p: [] for p in PROVIDERS}, 0
    prefix = os.path.join(mount, "__all__") + os.sep
    for folder, _, names in walk(library):
        for name in names:
            path = os.path.join(folder, name)
            try:
                target = readlink(path)
            except OSError:
                target = path  # A real file: on the local disk.
            if not target.startswith(prefix):
                if not name.endswith((".nfo", ".srt", ".ass", ".jpg", ".png")):
                    total += 1
                continue
            total += 1
            provider = torrents.get(target[len(prefix):].split(os.sep, 1)[0])
            if provider:
                held[provider].append(path)
    return held, total


def share_line(provider, shares):
    held, total = shares.get("counts", {}).get(provider), shares.get("total")
    if not held or not total:
        return ""
    return f"It holds {round(100 * held / total)}% of the library ({held:,} of {total:,} files)."


def timed(test, path, timeout=60):
    """test(path), or False when it takes longer than timeout (a read stuck in a dead provider)."""
    result = []
    thread = threading.Thread(target=lambda: result.append(test(path)), daemon=True)
    thread.start()
    thread.join(timeout)
    return bool(result and result[0])


def read_test(paths, readable, sample=3, choose=random.sample):
    """None with nothing to test, else whether any of `sample` random files reads."""
    if not paths:
        return None
    return any(timed(readable, p) for p in choose(paths, min(sample, len(paths))))


def down(state):
    """Providers down now (status page or reads), for pausing the cleanup and the read check."""
    with state.lock:
        return sorted(p for p, s in state.data.get("debrid", {}).get("providers", {}).items() if s.get("down"))


def down_since(state, start):
    """Whether any provider was down at some point since `start`."""
    with state.lock:
        return state.data.get("debrid", {}).get("downSeen", 0) >= start


def send(notify, message, provider):
    try:
        notify(message)
        return True
    except Exception as error:
        print(f"debrid watch: {provider} alert failed ({type(error).__name__}); will retry", flush=True)
        return False


def status_tick(state, provider, page, now, notify, shares):
    """Alert on the status page's state changes and on maintenance announced ahead."""
    current, reports = page_status(page)
    url = PROVIDERS[provider]["page"]
    with state.lock:
        s = state.data.setdefault("debrid", {}).setdefault("providers", {}).setdefault(provider, {})
        previous = s.get("page")
        announced = s.setdefault("announced", [])
    if previous is None:  # First look: a provider already down is news too.
        previous = "operational"
        with state.lock:
            s["page"] = previous
            state.save()
    if current != previous:
        active = [r for r in reports if r["starts"] and r["starts"] <= now and (not r["ends"] or r["ends"] > now)]
        lines, title = [], f"{provider} {WORDS.get(current, current)}"
        if current == "operational":
            priority, tags = 2, ["white_check_mark"]
            if s.get("pageSince"):
                title += f", after {duration(now - s['pageSince'])}"
            if s.get("readsFailing"):
                lines.append("Its status page says so, but its files still don't read here.")
            else:
                lines.append("Its files play again.")
        else:
            priority = 5 if current == "downtime" else 3
            tags = ["rotating_light"] if current == "downtime" else ["construction"]
            share = share_line(provider, shares)
            lines.append((share + " Those files may not play until it's back.").strip()
                         if current in DOWN_STATES else (share + " Some of those may play slowly or not at all.").strip())
            for r in active[:1]:
                lines.append(f"{r['title']}" + (f", until {local_time(r['ends'], now)}." if r["ends"] else "."))
        message = {"title": title, "message": "\n".join(lines), "priority": priority, "tags": tags, "click": url,
                   "sequence_id": f"debrid-{provider}"}
        if not send(notify, message, provider):
            return
        with state.lock:
            if previous == "operational":
                s["pageSince"] = now
            elif current == "operational":
                s.pop("pageSince", None)
            s["page"] = current
            s["pageAlerted"] = current != "operational"
            state.save()
    for r in reports:
        if r["id"] in announced or not r["starts"] or r["starts"] <= now:
            continue
        window = f"{local_time(r['starts'], now)}" + (f" to {local_time(r['ends'], r['starts'])}" if r["ends"] else "")
        message = {"title": f"{provider} maintenance {window}",
                   "message": "\n".join(x for x in (r["title"], share_line(provider, shares)
                                                    + " Those files may not play during it.") if x.strip()),
                   "priority": 3, "tags": ["calendar"], "group": "log", "click": url}
        if send(notify, message, provider):
            with state.lock:
                announced.append(r["id"])
                del announced[:-50]
                state.save()


def reads_tick(state, provider, result, notify, shares, now=None):
    """Alert when none of a provider's sampled files read twice in a row, unless its status page
    already said it was down; and quietly when they read again."""
    if result is None:
        return
    now = time.time() if now is None else now
    with state.lock:
        s = state.data.setdefault("debrid", {}).setdefault("providers", {}).setdefault(provider, {})
        misses = 0 if result else s.get("misses", 0) + 1
        s["misses"] = misses
        failing = misses >= 2
        was = s.get("readsFailing", False)
        s["readsFailing"] = failing
        state.save()
        explained = s.get("page") in DOWN_STATES
    if failing and not was and not explained:
        share = share_line(provider, shares)
        message = {"title": f"{provider} files don't play",
                   "message": f"None of the library files tried on {provider} read, twice in a row, though its"
                              f" status page says {s.get('page') or 'operational'}. {share} Those files may not"
                              " play until it recovers.",
                   "priority": 5, "tags": ["rotating_light"], "click": PROVIDERS[provider]["page"],
                   "sequence_id": f"debrid-reads-{provider}"}
        if send(notify, message, provider):
            with state.lock:
                s["readAlerted"] = now
                state.save()
        else:
            with state.lock:
                s["readsFailing"] = False  # Try the alert again next time.
                state.save()
    elif not failing and was and s.get("readAlerted"):
        since = s["readAlerted"] if s["readAlerted"] is not True else now
        message = {"title": f"{provider} files play again", "message": f"After {duration(now - since)}.",
                   "priority": 2, "tags": ["white_check_mark"], "sequence_id": f"debrid-reads-{provider}"}
        if send(notify, message, provider):
            with state.lock:
                s["readAlerted"] = False
                state.save()
        else:
            with state.lock:
                s["readsFailing"] = True
                state.save()


def mark_down(state, now):
    with state.lock:
        d = state.data.setdefault("debrid", {})
        changed = False
        for s in d.get("providers", {}).values():
            is_down = s.get("page") in DOWN_STATES or s.get("readsFailing", False)
            if s.get("down") != is_down:
                s["down"] = is_down
                changed = True
            if is_down:
                d["downSeen"] = now
                changed = True
        if changed:
            state.save()


def expiry(provider, account):
    """When the provider's subscription ends (seconds), from its account API's answer."""
    if provider == "TorBox":
        return parse_time((account.get("data") or {}).get("premium_expires_at"))
    return parse_time(account.get("expiration"))


def expiry_tick(state, provider, ends, now, notify, shares=None, warn=(7, 1, 0)):
    """Warn once a week before the subscription ends, once the day before, and once when it has."""
    if not ends:
        return
    days = (ends - now) / 86400
    with state.lock:
        s = state.data.setdefault("debrid", {}).setdefault("expiry", {}).setdefault(provider, {})
        if s.get("ends") != ends:  # Renewed (or first seen): the warnings start over.
            s.clear()
            s["ends"] = ends
            state.save()
        warned = s.get("warned")
    due = [w for w in warn if days <= w]
    if not due or (warned is not None and warned <= min(due)):
        return
    if days <= 0:
        title, priority = f"{provider} subscription ended", 5
    else:
        left = "tomorrow" if days <= 1 else f"in {int(days)} days"
        title, priority = f"{provider} subscription ends {left}", 4 if days <= 1 else 3
    share = share_line(provider, shares or {})
    message = {"title": title, "message": f"It ends {local_time(ends, now)}. {share} Renew it (tap), or those files"
                                          f" stop playing.".replace("  ", " "), "priority": priority, "tags": ["credit_card"],
               "click": PROVIDERS[provider]["renew"], "sequence_id": f"expiry-{provider}",
               "group": "problems" if priority == 5 else "todo"}  # ended: files stop playing now
    if send(notify, message, provider):
        with state.lock:
            s["warned"] = min(due)
            state.save()


# The library's files on each provider, from the last library_shares (too many to keep in the state).
PATHS = {}


def watch_tick(state, now, notify, env=os.environ, fetch=get_json, readable=None, shares_of=library_shares,
               share_interval=3600, expiry_interval=86400, cache=PATHS):
    """One round of the watch: library shares hourly, then status page and reads for each provider,
    then subscription ends daily."""
    providers = [p for p, c in PROVIDERS.items() if env.get(c["key"])]
    library, mount = env.get("LIBRARY_DIR", "/srv/library"), env.get("DEBRID_MOUNT", "/srv/debrid")
    with state.lock:
        d = state.data.setdefault("debrid", {})
        shares = d.setdefault("shares", {})
    if not cache or now - shares.get("at", 0) >= share_interval:
        try:
            found, total = shares_of(library, mount)
        except OSError as error:
            print(f"debrid watch: library shares failed ({type(error).__name__})", flush=True)
        else:
            cache.clear()
            cache.update(found)
            with state.lock:
                shares.update(at=now, total=total, counts={p: len(v) for p, v in found.items()})
                state.save()
    paths = cache
    mount_ok = os.path.isdir(os.path.join(mount, "__all__"))
    for provider in providers:
        try:
            status_tick(state, provider, fetch(PROVIDERS[provider]["status"]), now, notify, shares)
        except (OSError, ValueError) as error:
            print(f"debrid watch: {provider} status page failed ({type(error).__name__})", flush=True)
        if readable and mount_ok:  # A dead mount is mount-watch's to report.
            reads_tick(state, provider, read_test(paths.get(provider) or [], readable), notify, shares, now)
    mark_down(state, now)
    with state.lock:
        due = now >= d.get("expiryCheckedAt", 0) + expiry_interval
    if due:
        for provider in providers:
            try:
                ends = expiry(provider, fetch(PROVIDERS[provider]["account"], env[PROVIDERS[provider]["key"]]))
            except (OSError, ValueError) as error:
                print(f"debrid watch: {provider} account failed ({type(error).__name__})", flush=True)
                continue
            expiry_tick(state, provider, ends, now, notify, shares)
        with state.lock:
            d["expiryCheckedAt"] = now
            state.save()


def watch(state, notify, readable, interval=300):
    while True:
        try:
            watch_tick(state, time.time(), notify, readable=readable)
        except Exception as error:
            print(f"debrid watch: failed ({type(error).__name__}); will retry later", flush=True)
        time.sleep(interval)
