#!/usr/bin/env python3
"""Tell the phone when someone signs in to the server over SSH in a way worth noticing, or a new
device joins the tailnet.

    scripts/sign-in-watch.py [--dry-run]

Every two minutes this reads what the two ways in wrote to the journal since its last run: OpenSSH
on port 22, and Tailscale SSH, which answers on the tailnet address without OpenSSH. Coding agents
sign in dozens of times a day, so one alert lists only:

- a sign-in from a source that hasn't signed in before. The same way in, address and account is
  known after its first time. A tailnet address is named by its device in Tailscale;
- every sign-in as root;
- FAILED or more failed sign-ins over port 22 from one address within an hour, told once a day.

Each run also reads the devices in the tailnet from `tailscale status --json` and lists, in an alert
of its own, the ones it hasn't seen before: the owner's own, tagged (the apps are tag:homeserver) or
another account's. A device removed from the tailnet is forgotten, so it is told again if it comes
back. A run where Tailscale doesn't answer or isn't running leaves the devices it knows as they are.

The first run only learns the sign-ins already in the journal and the devices already in the
tailnet, so installing it sends nothing. --dry-run prints what it read and what it would send, and
keeps the state.

The timer that scripts/bootstrap-host.sh installs runs this as the repo's owner with the
systemd-journal group, which reads both services' lines: nothing here needs root. State in
$STATE_DIRECTORY.
"""
import argparse
import json
import os
import re
import runpy
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))

FAILED = 10  # failed connections from one address within WINDOW: a person mistyping makes two or three
WINDOW = 3600
QUIET = 86400  # an address told about once isn't told about again for this long
JOURNAL = ["journalctl", "-u", "ssh*", "-u", "tailscaled", "-o", "json", "--output-fields=MESSAGE", "--no-pager",
           "--grep", "ssh-session|Accepted |Invalid user |Failed |authenticating user |invalid user "]
WAYS = {"tailscale": ("over Tailscale", "a device"), "ssh": ("over SSH (port 22)", "an address")}
DEVICES_PAGE = "https://login.tailscale.com/admin/machines"

# Tailscale names the connection first and grants it in a later line of the same session.
TAILSCALE_NEW = re.compile(r'ssh-session\((\S+)\): handling new SSH connection from (.+) \((\S+)\) to ssh-user "(.*)"')
TAILSCALE_IN = re.compile(r'ssh-session\((\S+)\): access granted to .+ as ssh-user ".*"')
OPENSSH_IN = re.compile(r"Accepted \S+ for (\S+) from (\S+) port \d+")
# One failed connection writes two or three of these, with the same address and port.
OPENSSH_FAILED = re.compile(r"(?:Invalid user .*? from|Failed \S+ for .*? from|"
                            r"(?:Connection closed by|Disconnected from) (?:authenticating|invalid) user .*?) (\S+) port (\d+)")


def journal(cursor, run=subprocess.run):
    """([(time, message)] after the cursor, or the whole journal without one; the last entry's cursor)."""
    r = run(JOURNAL + ([f"--after-cursor={cursor}"] if cursor else []), capture_output=True, text=True, timeout=300)
    if r.returncode and (r.returncode != 1 or r.stdout or r.stderr):  # 1 alone: no line matched --grep
        raise SystemExit(f"journalctl failed: {r.stderr.strip()}")
    entries = [json.loads(line) for line in r.stdout.splitlines()]

    def text(message):  # journald gives a message that isn't UTF-8 as its bytes
        return bytes(message).decode(errors="replace") if isinstance(message, list) else message or ""
    return ([(int(e["__REALTIME_TIMESTAMP"]) / 1e6, text(e.get("MESSAGE"))) for e in entries],
            entries[-1]["__CURSOR"] if entries else cursor)


def read(entries, pending):
    """(sign-ins as (way, account, address, Tailscale login), failures as (address, port, time), the
    Tailscale connections not granted yet). pending: the last run's, as the grant can fall in this run."""
    signins, failures, fresh = [], [], {}
    for at, message in entries:
        if m := TAILSCALE_NEW.search(message):
            fresh[m[1]] = [m[2], m[3], m[4]]
        elif m := TAILSCALE_IN.search(message):
            login, address, account = fresh.pop(m[1], None) or pending.get(m[1]) or (None, None, None)
            if address:
                signins.append(("tailscale", account, address, login))
        elif m := OPENSSH_IN.match(message):
            signins.append(("ssh", m[1], m[2], None))
        elif m := OPENSSH_FAILED.match(message):
            failures.append((m[1], m[2], at))
    return signins, failures, fresh


def check(entries, state, now, names=None):
    """(the alert as an ntfy message() or None, the new state) for the journal entries since the last run.
    names: devices()'s {tailnet address: device name}."""
    signins, failures, pending = read(entries, state.get("pending", {}))
    known = {tuple(k) for k in state.get("known", [])}
    if "known" not in state:  # the first run
        known |= {s[:3] for s in signins}
        return None, {"known": sorted(known), "pending": pending, "failed": {}, "told": {}}
    told = {a: t for a, t in state.get("told", {}).items() if now - t < QUIET}
    failed = {a: dict(ports) for a, ports in state.get("failed", {}).items()}
    for address, port, at in failures:
        failed.setdefault(address, {})[port] = at
    failed = {a: kept for a, ports in failed.items() if (kept := {p: t for p, t in ports.items() if now - t < WINDOW})}
    told_now = [a for a, ports in sorted(failed.items()) if len(ports) >= FAILED and a not in told]
    told |= dict.fromkeys(told_now, now)
    notable = {}  # (way, account, address): [new, login, times]
    for way, account, address, login in signins:
        key = (way, account, address)
        if key not in known or account == "root":
            notable.setdefault(key, [key not in known, login, 0])[2] += 1
        known.add(key)
    new_state = {"known": sorted(known), "pending": pending, "failed": failed, "told": told}
    if not notable and not told_now:
        return None, new_state
    names = names or {}

    def where(address):
        return f"{names[address]}, {address}" if names.get(address) else address
    lines = []
    for (way, account, address), (new, login, times) in notable.items():
        over, what = WAYS[way]
        source = f"{what} that has not signed in before ({where(address)})" if new else where(address)
        lines.append(f"{account} from {source}, {over}" + (f" with the account {login}" if login else "")
                     + (f", {times} times" if times > 1 else "") + ".")
    lines += [f"{len(failed[a])} failed sign-ins from {where(a)} in the last hour, {WAYS['ssh'][0]}." for a in told_now]
    tailscale = any(way == "tailscale" for way, _, _ in notable)
    body = (lines[0] if len(lines) == 1 else "\n".join("- " + line for line in lines)) + (
        "\nIf you don't know the device, remove it from your tailnet: the tap opens the list." if tailscale else "")
    title = ("Someone signed in to the server as root" if any(account == "root" for _, account, _ in notable)
             else "New sign-in to the server" if notable else "Failed sign-ins to the server")
    return ntfy["message"](title, body, 4 if notable else 3, tags=["key" if notable else "no_entry"],
                           click=DEVICES_PAGE if tailscale else None), new_state


def tailnet(run=subprocess.run):
    """`tailscale status --json`, None when Tailscale is missing, fails or isn't running."""
    try:
        status = json.loads(run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=30,
                                check=True).stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return status if isinstance(status, dict) and status.get("BackendState") == "Running" else None


def name(node):
    return (node.get("DNSName") or "").split(".")[0] or node.get("HostName")


def devices(status):
    """{tailnet address: its device's name}, {} without a tailnet()."""
    status = status or {}
    return {ip: name(node) for node in [status.get("Self") or {}, *(status.get("Peer") or {}).values()]
            for ip in node.get("TailscaleIPs") or []}


def joined(status, known):
    """(the alert as an ntfy message() or None, the device IDs to remember) for the devices in the tailnet.
    known: the IDs remembered last run, None before the first. Without a tailnet(), or with no device
    where some were known (a read that came back empty), known stays as it is."""
    peers = {p["ID"]: p for p in ((status or {}).get("Peer") or {}).values() if p.get("ID")}
    if status is None or (known and not peers):
        return None, known
    new = sorted((p for i, p in peers.items() if known is not None and i not in known), key=name)
    if not new:
        return None, sorted(peers)
    me, users = status.get("Self", {}).get("UserID"), status.get("User") or {}

    def what(p):
        if tags := p.get("Tags"):
            kind = "one of the server's apps" if "tag:homeserver" in tags else "a tagged device"
            return f"{kind} ({', '.join(tags)})"
        if p.get("UserID") == me:
            return "one of your own devices"
        login = (users.get(str(p.get("UserID"))) or {}).get("LoginName")
        return "a device of another account" + (f", {login}" if login else "")
    lines = [name(p) + (f" ({p['OS']})" if p.get("OS") else "") + f", {what(p)}." for p in new]
    body = ((lines[0] if len(lines) == 1 else "\n".join("- " + line for line in lines))
            + "\nIf you don't know a device, remove it from your tailnet: the tap opens the list.")
    title = ("A new device joined" if len(new) == 1 else "New devices joined") + " your Tailscale network"
    return ntfy["message"](title, body, 4 if any(not p.get("Tags") for p in new) else 3, tags=["new"],
                           click=DEVICES_PAGE), sorted(peers)


def readable():
    """Whether this process reads the system journal: without the systemd-journal group, journalctl
    shows nothing of the two services and says nothing about it."""
    machine = Path("/etc/machine-id").read_text().strip()
    return any(os.access(Path(folder, machine, "system.journal"), os.R_OK) for folder in ("/var/log/journal", "/run/log/journal"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print what it read and would send, keep the state")
    args = ap.parse_args()
    if not readable():
        raise SystemExit("can't read the system journal: run it with the systemd-journal group, as the timer does "
                         "(sudo systemctl start homeserver-sign-in-watch), or with sudo")
    path = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/homeserver-sign-in-watch")) / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    entries, cursor = journal(state.get("cursor"))
    status = tailnet()
    alert, new = check(entries, state, time.time(), devices(status))
    joined_alert, ids = joined(status, state.get("devices"))
    new["cursor"] = cursor
    if ids is not None:
        new["devices"] = ids
    print(f"{len(entries)} journal lines read, {len(new['known'])} known sources"
          + ("" if "known" in state else " (first run: learned, nothing sent)"))
    if status is None:
        print("tailnet not read: devices skipped")
    else:
        print(f"{len(status.get('Peer') or {})} devices in the tailnet"
              + ("" if "devices" in state else " (first look: learned, nothing sent)"))
    for alert in filter(None, [alert, joined_alert]):
        print(f"alert: {alert['title']}: {alert['message']}")
        if not args.dry_run:
            ntfy["send"](alert)  # raises before the state is saved, so the next run sends it again
    if not args.dry_run:
        path.write_text(json.dumps(new))


if __name__ == "__main__":
    main()
