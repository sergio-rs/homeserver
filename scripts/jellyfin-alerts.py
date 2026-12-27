#!/usr/bin/env python3
"""Tell the phone right away when a shared Jellyfin user watches something, can't play it, or can't sign in.

    scripts/jellyfin-alerts.py [--dry-run]

Follows Jellyfin's activity log for the users in JELLYFIN_ALERT_USERS (comma-separated, from
.env). What they start watching and failed sign-ins go to the family topic (NTFY_JELLYFIN_TOPIC,
empty: homeserver-jellyfin), one message per episode that turns into "watched …, 55 min" when they
stop; a locked-out account and plays that fail on the server (unreadable files, transcoding
failures) are problems, on the main topic. Jellyfin logs those without the user, so they're matched by the item
the user started around then. Errors only the app sees (it can't play the format, no network)
never reach the server and aren't reported.

Remembers where it got to in $STATE_DIRECTORY; the first run only marks where to start. Run every
minute by the timer that scripts/bootstrap-host.sh installs.
"""
import argparse
import hashlib
import json
import os
import re
import runpy
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
report = runpy.run_path(str(ROOT / "scripts/jellyfin-report.py"))
load_env, container_ip, Jellyfin = report["load_env"], report["container_ip"], report["Jellyfin"]
when, PLAYING, minutes = report["when"], report["PLAYING"], report["minutes"]
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
message = ntfy["message"]
link = ntfy["link"]
# The activity-log entries worth a message right away. Connects and disconnects aren't: the plays
# say they're using it, and the daily report (scripts/jellyfin-report.py) has the rest.
TYPES = ("VideoPlayback", "VideoPlaybackStopped", "AuthenticationFailed", "UserLockedOut")
# A failed request for a video's stream, in the server log:
# [2026-10-19 04:01:15.338 +02:00] [ERR] [58] Jellyfin.Api.Middleware.ExceptionMiddleware: Error
# processing request: "Input/output error : '/srv/debrid/…'". URL "GET" "/Videos/181c…/stream".
REQUEST_ERROR = re.compile(r'^\[([^]]+)\] \[ERR\] \[\d+\] Jellyfin\.Api\.Middleware\.ExceptionMiddleware: '
                           r'Error processing request(?:: "(.*)")?\. URL "\w+" "/videos/([0-9a-f-]+)/', re.I)
# How far apart a failed request and the play it belongs to can be.
ERROR_WINDOW = timedelta(minutes=2)
# A play stopped sooner was a mis-tap or a skip: not worth a message. Entries are only sent once
# this old, so the stop of a short play is already in the log.
SHORT = timedelta(minutes=1)
# Starting what they started this recently again (seeking, reconnecting) isn't a new message.
REPEAT = timedelta(minutes=30)
# Players retry a failing file for a while; one message per item in this long.
ERROR_REPEAT = timedelta(minutes=30)


def norm(user_id):
    return (user_id or "").replace("-", "")


def watching(e, match, lasted=None):
    """The family message for a play's start or stop: one per episode, the stop replacing its start
    on the phone (the same sequence id for the user and the episode)."""
    title = match.group(1)
    who = re.split(r" (?:is playing|has finished playing) ", e["Name"], maxsplit=1)[0]
    device = e["Name"][match.end(1) + len(" on "):]
    sequence = "play-" + hashlib.sha1(f"{norm(e.get('UserId'))} {title}".encode()).hexdigest()[:16]
    if e["Type"] == "VideoPlayback":
        return message(f"{who} is watching {title}", f"On {device}.", 3, group="family", tags=["arrow_forward"],
                       sequence=sequence)
    return message(f"{who} watched {title}", f"{lasted}, on {device}." if lasted else f"On {device}.", 2,
                   group="family", tags=["stop_button"], sequence=sequence)


def alerts(entries, user_ids, names, last_id, upto=None):
    """ntfy message()s for each entry after last_id (up to upto) by one of user_ids, oldest first.

    entries are the newest few of the activity log, older ones included so a stop can say how
    long the play lasted and a start can tell it's a restart. One message per episode a sitting:
    a play stopped within SHORT isn't sent (start or stop), nor a start of what they already
    started in the last REPEAT. A failed sign-in has no user id, only the name it was tried with."""
    user_ids = {norm(u) for u in user_ids}
    entries = sorted(entries, key=lambda e: e["Id"])
    plays = [(e, m.group(1)) for e in entries if e["Type"] in ("VideoPlayback", "VideoPlaybackStopped")
             and (m := PLAYING.search(e["Name"]))]

    def start_of(stop, title):
        return next((s for s, t in reversed(plays) if s["Type"] == "VideoPlayback" and t == title
                     and s["Id"] < stop["Id"] and s.get("UserId") == stop.get("UserId")), None)

    def short(start, title):
        return any(e["Type"] == "VideoPlaybackStopped" and t == title and e.get("UserId") == start.get("UserId")
                   and start_of(e, title) is start and when(e) - when(start) < SHORT for e, t in plays)

    found = []
    for e in entries:
        if e["Id"] <= last_id or (upto is not None and e["Id"] > upto) or e["Type"] not in TYPES:
            continue
        text = e["Name"]
        if e["Type"] == "AuthenticationFailed":
            if not any(re.search(rf"\b{re.escape(n)}\b", text, re.I) for n in names):
                continue
            if e.get("ShortOverview"):
                text += f" ({e['ShortOverview']})"
            found.append(message("Failed Jellyfin sign-in", text + ". A mistyped password, most likely; several in "
                                 "a row lock the account.", 3, group="family", tags=["warning"]))
            continue
        if norm(e.get("UserId")) not in user_ids:
            continue
        if e["Type"] == "UserLockedOut":
            found.append(message("Jellyfin account locked", text + ". Unlock it in Jellyfin → Dashboard → Users "
                                 "(and reset the password if they forgot it).", 4, tags=["lock"],
                                 click=link("jellyfin", "/web/#/dashboard/users")))
            continue
        match = PLAYING.search(text)
        if not match:
            continue
        title, lasted = match.group(1), None
        if e["Type"] == "VideoPlayback":
            if short(e, title) or any(
                    s["Type"] == "VideoPlayback" and t == title and s["Id"] < e["Id"]
                    and s.get("UserId") == e.get("UserId") and when(e) - when(s) < REPEAT
                    and not short(s, title) for s, t in plays):
                continue
        else:
            start = start_of(e, title)
            if start:
                if when(e) - when(start) < SHORT:
                    continue
                lasted = minutes((when(e) - when(start)).total_seconds())
        found.append(watching(e, match, lasted))
    return found


def request_errors(log, since):
    """(time, item id, reason) for each failed video request in the server log after since."""
    lines = log.splitlines()
    for i, line in enumerate(lines):
        match = REQUEST_ERROR.match(line)
        if not match:
            continue
        stamp = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S.%f %z")
        # Without a message of its own, the exception is on the next line.
        message = match.group(2) or (lines[i + 1].split(": ", 1)[-1] if i + 1 < len(lines) else "")
        if stamp <= since or "canceled" in message:  # the player gave up on it, not an error
            continue
        if "Input/output error" in message:
            reason = "the file can't be read (debrid)"
        elif match_ffmpeg := re.search(r"FFmpeg exited with code (\d+)", message):
            reason = f"transcoding failed (FFmpeg code {match_ffmpeg.group(1)})"
        else:
            reason = message[:120] or "server error"
        yield stamp, norm(match.group(3)), reason


def play_errors(errors, entries, users, alerted):
    """ntfy message()s for each failed request on an item one of users ({name: id}) started around
    then, once per item; alerted ({item id: iso time} of earlier messages) is updated."""
    names = {norm(i): n for n, i in users.items()}
    plays = [e for e in entries if e["Type"] == "VideoPlayback" and norm(e.get("UserId")) in names]
    found = []
    for stamp, item, reason in errors:
        if item in alerted and stamp - datetime.fromisoformat(alerted[item]) < ERROR_REPEAT:
            continue
        play = next((e for e in plays if norm(e.get("ItemId")) == item
                     and abs(when(e) - stamp) <= ERROR_WINDOW), None)
        if not play:
            continue
        match = PLAYING.search(play["Name"])
        title = match.group(1) if match else "a video"
        hint = (" Its debrid link has probably gone stale: restart Decypharr, or delete the file in Sonarr/Radarr so it"
                " finds another release." if "debrid" in reason else " Another version of it may play: search for one"
                " in Sonarr/Radarr.")
        found.append(message(f"{names[norm(play['UserId'])]} couldn't play {title}", f"{reason[0].upper()}{reason[1:]}."
                             + hint, 4, tags=["x"], click=link("jellyfin", f"/web/#/details?id={item}")))
        alerted[item] = stamp.isoformat()
    return found


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print instead of notifying, keep the state")
    args = ap.parse_args()

    env = load_env()
    names = [n.strip() for n in env.get("JELLYFIN_ALERT_USERS", "").split(",") if n.strip()]
    if not names:
        return
    jf = Jellyfin(f"http://{container_ip('jellyfin')}:8096", env["JELLYFIN_API_KEY"])
    users = {u["Name"]: u["Id"] for u in jf.call("GET", "/Users")}
    for name in names:
        if name not in users:
            print(f"No Jellyfin user {name}", file=sys.stderr)
    watched = {n: users[n] for n in names if n in users}
    user_ids = list(watched.values())
    entries = jf.call("GET", "/System/ActivityLog/Entries?limit=200")["Items"]
    if not entries:
        return
    path = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/homeserver-jellyfin-alerts")) / "state.json"
    now = datetime.now(timezone.utc)
    newest = max(e["Id"] for e in entries)
    if not path.exists():
        if args.dry_run:
            print(f"No {path} yet: the first run only marks where to start.")
        else:
            path.write_text(json.dumps({"last_id": newest, "log_until": now.isoformat(), "alerted": {}}))
        return
    state = json.loads(path.read_text())
    log_until = datetime.fromisoformat(state["log_until"])
    # Only entries a minute old, so a short play's stop is in the log before its start is sent.
    settled = [e["Id"] for e in entries if now - when(e) >= SHORT]
    upto = max(settled, default=state["last_id"])
    found = alerts(entries, user_ids, names, state["last_id"], upto)
    # The server log is a few MB a day: only read it while they're watching something.
    if any(e["Type"] == "VideoPlayback" and norm(e.get("UserId")) in {norm(u) for u in user_ids}
           and when(e) > log_until - ERROR_WINDOW for e in entries):
        logs = sorted(l["Name"] for l in jf.call("GET", "/System/Logs") if re.fullmatch(r"log_\d+\.log", l["Name"]))
        for name in logs[-2:]:  # yesterday's too, around midnight
            req = urllib.request.Request(f"{jf.base}/System/Logs/Log?name={name}", headers={"Authorization": jf.auth})
            with urllib.request.urlopen(req, timeout=30) as resp:
                log = resp.read().decode(errors="replace")
            # A request can fail just before the play is logged, so look back a little; the
            # once-per-item rule drops what was already sent.
            found += play_errors(request_errors(log, log_until - ERROR_WINDOW), entries, watched,
                                 state["alerted"])
    for alert in found:
        if args.dry_run:
            print(f"{alert['title']}: {alert['message']}")
            continue
        ntfy["send"](alert, env, f"http://{container_ip('ntfy')}:8080/")
    if not args.dry_run:
        state["alerted"] = {k: v for k, v in state["alerted"].items()
                            if now - datetime.fromisoformat(v) < ERROR_REPEAT}
        path.write_text(json.dumps({**state, "last_id": max(upto, state["last_id"]), "log_until": now.isoformat()}))


if __name__ == "__main__":
    main()
