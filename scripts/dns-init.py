#!/usr/bin/env python3
"""Give AdGuard Home its login and start its DNS (make dns-init, after it's started).

A new AdGuard Home shows a first-run page to whoever opens it. This answers that page for you:
the user admin with DNS_ADMIN_PASSWORD from .env (generated when empty), its page kept on port
3000 and DNS on 53, with no limit of questions a second: AdGuard Home's own is 20 for the whole
home network together. One that is already set up is left as it is. Safe to run again.
"""
import base64
import json
import runpy
import secrets
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USER = "admin"


def http(url, body=None, login=None):
    """(status, text) of a GET, or of a POST of BODY as JSON. LOGIN is (user, password)."""
    headers = {"Content-Type": "application/json"}
    if login:
        headers["Authorization"] = "Basic " + base64.b64encode(":".join(login).encode()).decode()
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, ""


def set_up(base, password, call=http):
    """"new" after answering the first-run page, "ready" when PASSWORD already signs in, and
    "other login" when it is set up with a login that isn't the one in .env."""
    if call(f"{base}/control/status", login=(USER, password))[0] == 200:
        return "ready"
    if call(f"{base}/control/install/get_addresses")[0] != 200:
        return "other login"
    listen = lambda port: {"ip": "0.0.0.0", "port": port, "status": "", "can_autofix": False}
    status, _ = call(f"{base}/control/install/configure",
                     {"web": listen(3000), "dns": listen(53), "username": USER, "password": password})
    if status != 200:
        sys.exit(f"AdGuard Home refused its first setup (HTTP {status}): docker logs adguardhome says why.")
    status, _ = call(f"{base}/control/dns_config", {"ratelimit": 0}, login=(USER, password))
    if status != 200:
        print(f"AdGuard Home kept its limit of 20 questions a second for the whole home (HTTP {status}): "
              "set it to 0 in its page, Settings > DNS settings > Rate limit.")
    return "new"


def main():
    helpers = runpy.run_path(str(ROOT / "scripts/arr-init.py"))
    env = helpers["load_env"]()
    helpers["wait_ready"](["adguardhome"])
    password = env.get("DNS_ADMIN_PASSWORD") or secrets.token_hex(12)
    if not env.get("DNS_ADMIN_PASSWORD"):
        helpers["set_env"]("DNS_ADMIN_PASSWORD", password)
    done = set_up(f"http://{helpers['container_ip']('adguardhome')}:3000", password)
    if done == "other login":
        print("AdGuard Home: already set up, with a login that isn't DNS_ADMIN_PASSWORD in .env. Left as it is.")
    else:
        print(f"AdGuard Home: {'set up' if done == 'new' else 'already set up'} (user {USER}, password DNS_ADMIN_PASSWORD in .env).")
    if not env.get("DNS_LAN_IP"):
        print("AdGuard Home: it answers on this machine only until DNS_LAN_IP is set (./homeserver env set DNS_LAN_IP <address>, then ./homeserver up).")


if __name__ == "__main__":
    main()
