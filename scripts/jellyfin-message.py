#!/usr/bin/env python3
"""Leave someone a message on Jellyfin: it pops up in their app the next time they use it.

    scripts/jellyfin-message.py add NAME TITLE TEXT [--days 14]
    scripts/jellyfin-message.py list
    scripts/jellyfin-message.py cancel ID
    scripts/jellyfin-message.py deliver [--dry-run]

add, list and cancel are for you (make jellyfin-message and friends); deliver is run every minute
by the timer that scripts/bootstrap-host.sh installs. It sends each message once, to the app the
person used last, and waits while they're watching something, so nothing covers a film. They
dismiss the pop-up themselves. Two messages for one person go a minute apart, oldest first.

The family topic says when a message went out, or that it expired after --days without an app of
theirs to show it in. "Sent" means Jellyfin took it, not that they read it. Each waiting message is a file in
$STATE_DIRECTORY, so a reboot loses nothing. Run on the server host, as the repo's owner.
"""
import argparse
import json
import os
import runpy
import secrets
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
report = runpy.run_path(str(ROOT / "scripts/jellyfin-report.py"))
load_env, container_ip, Jellyfin = report["load_env"], report["container_ip"], report["Jellyfin"]
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
message = ntfy["message"]
DAYS = 14
# An app that's closed can stay listed for a while, and a message to it is lost: it has to have a
# live connection (SupportsRemoteControl) and have been used lately.
ACTIVE_SECONDS = 300


def inbox():
    return Path(os.environ.get("STATE_DIRECTORY", "/var/lib/homeserver-jellyfin-message"))


def norm(user_id):
    return user_id.replace("-", "").lower()


def waiting(folder):
    """The waiting messages, oldest first."""
    return [json.loads(path.read_text()) for path in sorted(folder.glob("*.json"))]


def leave(folder, user, title, text, days, now):
    """Queue a message for a Jellyfin user. The file appears whole, so deliver never reads half of it."""
    id = f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
    entry = {"id": id, "user_id": user["Id"], "name": user["Name"], "title": title, "text": text,
             "days": days, "expires": (now + timedelta(days=days)).isoformat()}
    partial = folder / f"{id}.part"
    partial.write_text(json.dumps(entry, ensure_ascii=False))
    partial.rename(folder / f"{id}.json")
    return entry


def target(sessions, user_id):
    """The session to show a message in: the app they used last, or None while they watch something."""
    mine = [s for s in sessions if norm(s.get("UserId", "")) == norm(user_id)]
    if any(s.get("NowPlayingItem") for s in mine):
        return None
    ready = [s for s in mine if s.get("SupportsRemoteControl")
             and "DisplayMessage" in (s.get("Capabilities") or {}).get("SupportedCommands", [])]
    return max(ready, key=lambda s: s.get("LastActivityDate", ""), default=None)


def device(session):
    return (session.get("DeviceName") or session.get("Client") or "their app").replace("+", " ")


def sent(entry, session):
    return message(f"Jellyfin message sent to {entry['name']}", f"\"{entry['title']}\", on {device(session)}.",
                   group="family")


def expired(entry):
    return message(f"Jellyfin message for {entry['name']} expired",
                   f"\"{entry['title']}\": no app of theirs could show it in {entry['days']} days, so it wasn't sent.",
                   group="family")


def deliver(jf, folder, send, now, dry_run=False):
    """Send what can go now and drop what expired. A message that went is never sent again, even if
    telling the phone fails; an expiry is retried until the phone has heard."""
    pending = []
    for entry in waiting(folder):
        if now < datetime.fromisoformat(entry["expires"]):
            pending.append(entry)
        elif dry_run:
            print(f"Would expire {entry['id']} for {entry['name']}")
        else:
            send(expired(entry))
            (folder / f"{entry['id']}.json").unlink()
    if not pending:
        return
    sessions = jf.call("GET", f"/Sessions?activeWithinSeconds={ACTIVE_SECONDS}")
    served = set()
    for entry in pending:
        session = None if entry["user_id"] in served else target(sessions, entry["user_id"])
        if session is None:
            continue
        served.add(entry["user_id"])
        if dry_run:
            print(f"Would send {entry['id']} to {entry['name']}, on {device(session)}")
            continue
        jf.call("POST", f"/Sessions/{session['Id']}/Message", {"Header": entry["title"], "Text": entry["text"]})
        (folder / f"{entry['id']}.json").unlink()
        try:
            send(sent(entry, session))
        except (OSError, subprocess.CalledProcessError) as e:
            print(f"Sent {entry['id']}, but ntfy didn't take the notice: {e}", file=sys.stderr)


def jellyfin(env):
    return Jellyfin(f"http://{container_ip('jellyfin')}:8096", env["JELLYFIN_API_KEY"])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = ap.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="leave a message for someone")
    add.add_argument("name")
    add.add_argument("title")
    add.add_argument("text")
    add.add_argument("--days", type=int, default=DAYS, help=f"give up after this many days (default {DAYS})")
    commands.add_parser("list", help="the messages still waiting")
    cancel = commands.add_parser("cancel", help="drop a waiting message")
    cancel.add_argument("id")
    run = commands.add_parser("deliver", help="send what can go now (the timer runs this)")
    run.add_argument("--dry-run", action="store_true", help="print what would happen, send nothing")
    args = ap.parse_args()

    folder = inbox()
    if not folder.is_dir():
        sys.exit(f"{folder} doesn't exist yet: its timer comes from sudo scripts/bootstrap-host.sh.")
    now = datetime.now(timezone.utc)
    if args.command == "add":
        if not args.title.strip() or not args.text.strip():
            sys.exit("The message needs a title and a text.")
        if args.days < 1:
            sys.exit("--days has to be at least 1.")
        users = jellyfin(load_env()).call("GET", "/Users")
        user = next((u for u in users if u["Name"].lower() == args.name.lower()), None)
        if user is None:
            sys.exit(f"No Jellyfin user {args.name}. There are: {', '.join(sorted(u['Name'] for u in users))}.")
        entry = leave(folder, user, args.title, args.text, args.days, now)
        print(f"Waiting for {entry['name']} until {entry['expires'][:10]}: {entry['id']}")
    elif args.command == "list":
        for entry in waiting(folder):
            print(f"{entry['id']}  {entry['name']}  until {entry['expires'][:10]}  {entry['title']}: {entry['text']}")
    elif args.command == "cancel":
        if not any(entry["id"] == args.id for entry in waiting(folder)):
            sys.exit(f"No waiting message {args.id}.")
        (folder / f"{args.id}.json").unlink()
        print(f"Cancelled {args.id}")
    elif waiting(folder):
        env = load_env()
        deliver(jellyfin(env), folder, lambda m: ntfy["send"](m, env), now, args.dry_run)


if __name__ == "__main__":
    main()
