#!/usr/bin/env python3
"""Make Syncthing private and give its page a login (make sync-init, after it's started).

Turns off global and local discovery, relays and NAT traversal, so it never announces itself or
relays through public servers: devices reach it over the tailnet only. If its page has no login
yet, sets one: your user name and SYNCTHING_PASSWORD from .env (generated when empty). A login
already set is left as it is. Safe to run again.
"""
import getpass
import json
import re
import runpy
import secrets
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
helpers = runpy.run_path(str(ROOT / "scripts/arr-init.py"))
PRIVATE = {"globalAnnounceEnabled": False, "localAnnounceEnabled": False, "relaysEnabled": False,
           "natEnabled": False}


def api_key(config_xml):
    match = re.search(r"<apikey>([^<]+)</apikey>", config_xml)
    if not match:
        raise SystemExit("Syncthing has no API key yet: start it first (./homeserver up).")
    return match.group(1)


def main():
    env = helpers["load_env"]()
    key = api_key((Path(env["APPDATA_DIR"]) / "syncthing/config/config.xml").read_text())
    base = f"http://{helpers['container_ip']('syncthing')}:8384/rest/config"

    def call(method, path, body=None):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                     method=method, headers={"X-API-Key": key, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            text = r.read()
        return json.loads(text) if text else None

    call("PATCH", "/options", PRIVATE)
    if not call("GET", "/gui").get("user"):
        password = env.get("SYNCTHING_PASSWORD") or secrets.token_urlsafe(18)
        if not env.get("SYNCTHING_PASSWORD"):
            helpers["set_env"]("SYNCTHING_PASSWORD", password)
        call("PATCH", "/gui", {"user": getpass.getuser(), "password": password})
        print(f"Syncthing: page login set (user {getpass.getuser()}, password SYNCTHING_PASSWORD in .env).")
    print("Syncthing: private (no discovery, relays or NAT traversal).")


if __name__ == "__main__":
    main()
