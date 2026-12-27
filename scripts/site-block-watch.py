#!/usr/bin/env python3
"""Tell the phone when the networks around the server can't reach a website's Cloudflare addresses,
and when they can again.

    scripts/site-block-watch.py [--dry-run] [--log]

Some networks at times can't reach Cloudflare-hosted addresses (a different set each time, on and
off for hours), and every site behind those addresses goes with them. Each host in SITE_BLOCK_HOSTS
(comma-separated; empty: off) has each of its IPv4 addresses tried directly: a TLS handshake and a
HEAD request, for / or for the path an entry gives after the host (media.example.com/robots.txt:
for a host with nothing at /, so the checks aren't a 404 each in its statistics). Any answer
counts. One that doesn't answer is tried again through the warp container's proxy, which no block
reaches. It answering there means blocked; failing there too means down for everyone, which an
uptime check reports, so this stays quiet about it. Without the warp container (it comes with the
automation module) no address can be called blocked, so nothing is ever sent, and each run says so
on stderr. SITE_BLOCK_COUNTRY, SITE_BLOCK_NETWORKS and SITE_BLOCK_KIND are how the messages name
where the block is and what it is; without them they say "here" and "network block".

A block seen on two runs in a row (CONFIRM) is one message: on problems when a host has no address
left that works, on the server log when it still has one (browsers move on to it). Growing from the
one to the other is told once more; nothing else is until it has been gone for SETTLE, then one
message says how long it lasted. Each block is a line in windows.jsonl beside the state; --log
prints them. State in $STATE_DIRECTORY; run every five minutes by the timer that
scripts/bootstrap-host.sh installs.
"""
import argparse
import json
import os
import re
import runpy
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
message, duration, names = ntfy["message"], ntfy["duration"], ntfy["names"]

TIMEOUT = 5         # seconds for one address to finish its handshake and answer
CONFIRM = 4 * 60    # blocked this long (two runs) before the phone hears
SETTLE = 10 * 60    # unblocked this long before it counts as over
SEQ = "site-block"


def reach(host, ip, proxy=None, timeout=TIMEOUT, path="/"):
    """Whether ip answers an HTTPS request for host, directly or through an HTTP proxy (ip, port)."""
    try:
        sock = socket.create_connection(proxy or (ip, 443), timeout=timeout)
        with sock:
            if proxy:
                sock.sendall(f"CONNECT {ip}:443 HTTP/1.1\r\nHost: {ip}:443\r\n\r\n".encode())
                if sock.recv(1024).split(b" ", 2)[1:2] != [b"200"]:
                    return False
            with ssl.create_default_context().wrap_socket(sock, server_hostname=host) as tls:
                tls.sendall(f"HEAD {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: homeserver-site-block-watch\r\n"
                            "Connection: close\r\n\r\n".encode())
                return tls.recv(16).startswith(b"HTTP/")
    except (OSError, IndexError):
        return False


def resolve(host):
    try:
        return sorted({a[4][0] for a in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)})
    except OSError:
        return []


def warp_proxy():
    """The warp container's proxy as (ip, port), None when it isn't running."""
    try:
        return ntfy["container_ip"]("warp"), 1080
    except (OSError, subprocess.CalledProcessError, IndexError):
        return None


def fetch(request, timeout=20, proxy=warp_proxy, build=None):
    """urlopen(request), tried once more through WARP's proxy when it gets no answer directly (a
    block). An HTTP error is an answer, so it isn't retried."""
    build = build or urllib.request.build_opener
    try:
        return build().open(request, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except OSError:
        if not (found := proxy()):
            raise
    response = build(urllib.request.ProxyHandler({"https": f"http://{found[0]}:{found[1]}"})).open(
        request, timeout=timeout)
    print(f"{request.host}: no answer directly, went through WARP", file=sys.stderr)
    return response


def targets(value):
    """SITE_BLOCK_HOSTS as {host: the path its request asks for}: "a.example,b.example/x.json" is
    {"a.example": "/", "b.example": "/x.json"}."""
    entries = (entry.strip().partition("/") for entry in value.split(","))
    return {host: "/" + path for host, _, path in entries if host}


def observe(hosts, proxy, resolve=resolve, reach=reach):
    """{host: {ip: "ok" | "blocked" | "down"}} for hosts, a {host: path}; a host that doesn't resolve
    is left out."""
    def status(host, ip):
        if reach(host, ip, path=hosts[host]):
            return "ok"
        return "blocked" if proxy and reach(host, ip, proxy, path=hosts[host]) else "down"
    return {host: {ip: status(host, ip) for ip in ips} for host in hosts if (ips := resolve(host))}


def warp_loss():
    try:
        stats = subprocess.run(["docker", "exec", "warp", "warp-cli", "tunnel", "stats"],
                               capture_output=True, text=True, check=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    if match := re.search(r"(?m)^Estimated loss: (\d+(?:\.\d+)?)%$", stats):
        return f"{float(match[1]):g}%"


def cloudflare_status(resolve=resolve, reach=reach, get_proxy=warp_proxy, loss=warp_loss):
    """Read-only snapshot of the host's IPv4 routes, separate from the site's block history."""
    control = "github.com"
    prowlarr = "indexers.prowlarr.com"
    apps = {"torrentio.strem.fun": "Torrentio", "api.torbox.app": "TorBox"}
    probes = (prowlarr, "example.com", "1.1.1.1", *apps)

    with ThreadPoolExecutor(max_workers=12) as pool:
        hosts = (*probes, control)
        answers = dict(zip(hosts, pool.map(resolve, hosts)))
        pairs = {(host, ip) for host, ips in answers.items() for ip in ips}

        def reachable(targets, proxy=None):
            return {pair for pair in pool.map(
                lambda p: p if reach(*p, proxy, timeout=3) else None, targets
            ) if pair is not None}

        direct = reachable(pairs)
        failing = {p for p in pairs - direct if p[0] != control}
        if not failing:
            if not all(answers[h] for h in probes):
                return "inconclusive", "Cloudflare block check inconclusive: some probe hosts did not resolve."
            return "no_block", "No Cloudflare block detected."
        if not any(h == control for h, _ in direct):
            return "inconclusive", "Cloudflare block check inconclusive: the direct GitHub control did not answer."
        proxy = get_proxy()
        warp = reachable(failing | {p for p in pairs if p[0] == control or p[0] in apps}, proxy) if proxy else set()

    if len({ip for _, ip in failing & warp}) < 2:
        if len({ip for _, ip in failing}) >= 2 and not warp:
            return "warp_down", ("Cloudflare block suspected: several addresses fail directly and "
                                 "WARP is not answering. Torrentio and TorBox are not covered by WARP.")
        return "inconclusive", "Cloudflare block check inconclusive: direct failures were not confirmed through WARP."

    prefix = "Cloudflare block active: direct fails"
    warp_hosts = {h for h, _ in warp}
    missing = [label for host, label in apps.items() if host not in warp_hosts]
    if missing:
        return "warp_degraded", f"{prefix}, but {' and '.join(missing)} did not answer through WARP."
    stats = f" (loss {packet_loss})" if (packet_loss := loss()) is not None else ""
    return "blocked", (f"{prefix}, WARP OK{stats} — Torrentio and TorBox reachable through WARP. "
                       "Prowlarr's definition-update error can be a symptom.")


def clock(ts):
    """"8 am", "7:05 pm": the 12-hour clock the phone reads."""
    t = datetime.fromtimestamp(ts)
    return f"{t.hour % 12 or 12}{f':{t.minute:02d}' if t.minute else ''} {'am' if t.hour < 12 else 'pm'}"


def severity(seen):
    """"full" when a host has blocked addresses and none that works, "partial" when some are
    blocked, None when none is, "unknown" when nothing works either way."""
    statuses = [s for ips in seen.values() for s in ips.values()]
    if "ok" not in statuses and "blocked" not in statuses:
        return "unknown"
    if any("blocked" in ips.values() and "ok" not in ips.values() for ips in seen.values()):
        return "full"
    return "partial" if "blocked" in statuses else None


def wording(env):
    """How the messages name where the block is and what it is, from SITE_BLOCK_COUNTRY,
    SITE_BLOCK_NETWORKS and SITE_BLOCK_KIND: ("in <country>", "<country>", the networks, the kind),
    or ("here", "Visitors here", "networks here", "network block")."""
    country = env.get("SITE_BLOCK_COUNTRY", "").strip()
    where = f"in {country}" if country else "here"
    return (where, country or "Visitors here", env.get("SITE_BLOCK_NETWORKS", "").strip() or f"networks {where}",
            env.get("SITE_BLOCK_KIND", "").strip() or "network block")


def start_message(window, words):
    where, _, networks, kind = words
    hosts = sorted({b.split()[0] for b in window["blocked"]})
    counts = "\n".join(f"- {h}: {sum(b.split()[0] == h for b in window['blocked'])} of {window['total'][h]} "
                       "addresses" for h in hosts)
    since = f"Since {clock(window['since'])}, {networks} block its Cloudflare addresses:\n{counts}\n"
    if window["worst"] == "full":
        return message(f"Visitors {where} can't open {names(hosts)}",
                       since + f"Through WARP it answers, so the site is fine: it's a {kind}. "
                       "You'll hear when it ends.", 3, tags=["no_entry"], sequence=SEQ)
    return message(f"{names(hosts)} partly blocked {where}",
                   since + "Browsers move on to an address that works, so it still opens, maybe slower. "
                   "You'll hear when it ends.", 2, group="log", sequence=SEQ)


def step(state, seen, now, words=wording({})):
    """Advance the state by one run's observation: ([messages], the window that just ended or None)."""
    level = severity(seen)
    if level == "unknown":
        return [], None
    blocked = sorted(f"{host} {ip}" for host, ips in seen.items() for ip, s in ips.items() if s == "blocked")
    window = state.get("open")
    if not window:
        if not level:
            state.pop("pending", None)
            return [], None
        since = state.setdefault("pending", now)
        if now - since < CONFIRM:
            return [], None
        del state["pending"]
        state["open"] = {"since": since, "worst": level, "blocked": blocked,
                         "total": {host: len(ips) for host, ips in seen.items()}}
        return [start_message(state["open"], words)], None
    if level:
        state.pop("clear", None)
        window["blocked"] = sorted(set(window["blocked"]) | set(blocked))
        if level == "full" and window["worst"] == "partial":
            window["worst"] = "full"
            return [start_message(window, words)], None
        return [], None
    end = state.setdefault("clear", now)
    if now - end < SETTLE:
        return [], None
    del state["open"], state["clear"]
    hosts = sorted({b.split()[0] for b in window["blocked"]})
    done = message(f"{words[1]} can open {names(hosts)} again",
                   f"The block lasted {duration(end - window['since'])}, {clock(window['since'])} to {clock(end)}.",
                   2, group="problems" if window["worst"] == "full" else "log", sequence=SEQ)
    return [done], {"start": window["since"], "end": end, "worst": window["worst"], "blocked": window["blocked"]}


def print_log(path):
    lines = path.read_text().splitlines() if path.exists() else []
    for w in map(json.loads, lines):
        day = datetime.fromtimestamp(w["start"]).strftime("%a %d %b")
        print(f"{day} {clock(w['start'])} to {clock(w['end'])} ({duration(w['end'] - w['start'])}), "
              f"{w['worst']}: {', '.join(w['blocked'])}")
    if not lines:
        print("No blocks yet.")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print instead of notifying, keep the state")
    ap.add_argument("--log", action="store_true", help="print the blocks seen so far and exit")
    args = ap.parse_args()

    directory = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/homeserver-site-block-watch"))
    if args.log:
        return print_log(directory / "windows.jsonl")
    env = ntfy["load_env"]()
    hosts = targets(env.get("SITE_BLOCK_HOSTS", ""))
    if not hosts:
        return
    path = directory / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    now = time.time()
    proxy = warp_proxy()
    if not proxy:
        print("The warp container isn't running, so an address that is blocked can't be told from one that is down, and "
              "this run reports no block. It comes with the automation module: ./homeserver enable automation, then "
              "./homeserver up", file=sys.stderr)
    seen = observe(hosts, proxy)
    print(" ".join(f"{host} {ip} {s}" for host, ips in seen.items() for ip, s in ips.items()) or "nothing resolved")
    messages, ended = step(state, seen, now, wording(env))
    for m in messages:
        print(f"{m['title']}: {m['message']}") if args.dry_run else ntfy["send"](m, env)
    if args.dry_run:
        return
    if ended:
        with open(directory / "windows.jsonl", "a") as log:
            log.write(json.dumps(ended) + "\n")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(path)


if __name__ == "__main__":
    main()
