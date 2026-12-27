#!/usr/bin/env python3
"""Send the phone a daily summary of what the people you share Jellyfin with watched.

    scripts/jellyfin-report.py [--dry-run]

Reports each user in JELLYFIN_REPORT_USERS (comma-separated, from .env) over the last 24 hours,
from Jellyfin's activity log: what they played, for how long and on which devices. The message
goes to the family topic (NTFY_JELLYFIN_TOPIC, empty: homeserver-jellyfin); none on a day nobody
opened Jellyfin. Run daily by the timer that scripts/bootstrap-host.sh installs.
"""
import argparse
import re
import runpy
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
jf_user = runpy.run_path(str(ROOT / "scripts/jellyfin-user.py"))
load_env, container_ip, Jellyfin = jf_user["load_env"], jf_user["container_ip"], jf_user["Jellyfin"]
# "Rosa is playing La ciudad dormida - El primer tren on Nova 5 Pro"
PLAYING = re.compile(r" (?:is playing|has finished playing) (.+) on [^ ].*$")
# "Rosa is online from Nova+5", "… is playing … on LG Smart TV"
DEVICE = re.compile(r" (?:is online from|is playing .+ on|has finished playing .+ on) (.+)$")
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))


def when(entry):
    # Jellyfin writes 7 fractional digits; fromisoformat takes up to 6.
    stamp = re.sub(r"(\.\d{6})\d+", r"\1", entry["Date"]).replace("Z", "+00:00")
    stamp = datetime.fromisoformat(stamp)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def summary(entries, user_id):
    """Report text for one user's activity-log entries (any order); None if they did nothing."""
    entries = sorted((e for e in entries if e.get("UserId", "").replace("-", "") == user_id.replace("-", "")),
                     key=when)
    watched, started, devices = {}, {}, []
    for e in entries:
        device = DEVICE.search(e["Name"])
        if device and device.group(1).replace("+", " ") not in devices:
            devices.append(device.group(1).replace("+", " "))
        match = PLAYING.search(e["Name"])
        if not match:
            continue
        title = match.group(1)
        if e["Type"] == "VideoPlayback":
            started.setdefault(title, when(e))
        elif e["Type"] == "VideoPlaybackStopped" and title in started:
            seconds = (when(e) - started.pop(title)).total_seconds()
            watched[title] = watched.get(title, 0) + seconds
    for title in started:  # still playing, or the stop wasn't logged
        watched.setdefault(title, 0)
    on = f"\nOn {ntfy['names'](devices)}." if devices else ""
    if not watched:
        return "Opened Jellyfin but watched nothing." + on if entries else None
    # Episodes are "Show - Episode": two or more of a show are one line.
    shows = {}
    for title, seconds in watched.items():
        shows.setdefault(title.split(" - ", 1)[0] if " - " in title else title, []).append((title, seconds))
    lines = [f"- {show} ({len(eps)} episodes): {minutes(sum(s for _, s in eps))}" if len(eps) > 1
             else f"- {eps[0][0]}: {minutes(eps[0][1])}" for show, eps in shows.items()]
    total = sum(watched.values())
    return "\n".join(lines) + (f"\n{minutes(total)} in all." if len(watched) > 1 and total >= 60 else "") + on


def minutes(seconds):
    if seconds < 60:
        return "under 1 min"
    hours, mins = divmod(round(seconds / 60), 60)
    return f"{hours} h {mins} min" if hours else f"{mins} min"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print instead of notifying")
    args = ap.parse_args()

    if not (ROOT / ".env").exists():  # bootstrap sets the timer before ./homeserver init makes .env
        return
    env = load_env()
    names = [n.strip() for n in env.get("JELLYFIN_REPORT_USERS", "").split(",") if n.strip()]
    if not names:
        return
    jf = Jellyfin(f"http://{container_ip('jellyfin')}:8096", env["JELLYFIN_API_KEY"])
    users = {u["Name"]: u["Id"] for u in jf.call("GET", "/Users")}
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    entries = jf.call("GET", "/System/ActivityLog/Entries?" + urllib.parse.urlencode(
        {"minDate": since, "hasUserId": "true", "limit": 1000}))["Items"]
    report = {}
    for name in names:
        if name not in users:
            print(f"No Jellyfin user {name}", file=sys.stderr)
            continue
        report[name] = summary(entries, users[name])
    alert = report_message(report)
    if args.dry_run or not alert:
        print(alert and f"{alert['title']}\n{alert['message']}" or "Nobody opened Jellyfin.")
        return
    ntfy["send"](alert, env, f"http://{container_ip('ntfy')}:8080/")


def report_message(report):
    """The day's message from {name: summary() or None}; None when nobody opened Jellyfin."""
    active = {name: text for name, text in report.items() if text}
    if not active:
        return None
    if len(report) == 1:
        (name, text), = active.items()
        return ntfy["message"](f"What {name} watched on Jellyfin", text, 2, group="family", tags=["tv"])
    body = "\n\n".join(f"{name}:\n{text or 'Nothing watched.'}" for name, text in report.items())
    return ntfy["message"]("What they watched on Jellyfin", body, 2, group="family", tags=["tv"])


if __name__ == "__main__":
    main()
