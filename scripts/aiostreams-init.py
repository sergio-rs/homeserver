#!/usr/bin/env python3
"""Create or update the homeserver's own AIOStreams setup from config/aiostreams/homeserver.json.

The setup only feeds the search adapter (services/torznab-torrentio); players such as Nuvio keep
their own setups, which this never touches. The file ships with no search sources: the ones the
person chooses (a JSON list of AIOStreams presets) come from local/aiostreams-presets.json, which
git ignores. The first run creates the setup and stores AIOSTREAMS_UUID, AIOSTREAMS_PASSWORD and
AIOSTREAMS_MANIFEST_URL in .env; later runs push the file again. Debrid keys come from .env ({{REAL_DEBRID_API_KEY}}, {{TORBOX_API_KEY}}); a service without a
key is left out, and they are sent to the instance in AIOSTREAMS_URL, which has no default. Then `make up` so the adapter picks up a new manifest URL.
"""
import base64
import json
import secrets
import string
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
CONFIG = ROOT / "config" / "aiostreams" / "homeserver.json"
PRESETS = ROOT / "local" / "aiostreams-presets.json"


def load_env():
    env = {}
    for line in ENV_FILE.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()  # ./homeserver writes '…' around a value with a space
            env[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] == "'" else v.strip('"')
    return env


def set_env(key, value):
    lines = ENV_FILE.read_text().splitlines()
    for i, line in reversed(list(enumerate(lines))):  # the last line for a key is the one that counts
        if line.startswith(f"{key}="):
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    ENV_FILE.write_text("\n".join(lines) + "\n")
    ENV_FILE.chmod(0o600)


def api(method, body, auth=None):
    headers = {"Content-Type": "application/json", "User-Agent": "homeserver-aiostreams-init"}
    if auth:
        headers["Authorization"] = "Basic " + base64.b64encode(":".join(auth).encode()).decode()
    req = urllib.request.Request(f"{env['AIOSTREAMS_URL']}/api/v1/user", data=json.dumps(body).encode(),
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.load(resp)["data"]
    except urllib.error.HTTPError as e:
        # The error body describes the invalid field; it never echoes credentials back.
        sys.exit(f"AIOStreams rejected the setup ({e.code}): {e.read().decode(errors='replace')[:500]}")


def build_config():
    keys = {"realdebrid": env.get("REAL_DEBRID_API_KEY"), "torbox": env.get("TORBOX_API_KEY")}
    cfg = json.loads(CONFIG.read_text())
    if PRESETS.exists():
        cfg["presets"] += json.loads(PRESETS.read_text())
    if not cfg["presets"]:
        sys.exit("No search source: list the AIOStreams presets you choose in local/aiostreams-presets.json "
                 "(docs/runbook.md, More search sources).")
    cfg["services"] = [s for s in cfg["services"] if keys.get(s["id"])]
    if not cfg["services"]:
        sys.exit("No debrid key in .env (make torbox-key / make debrid-key).")
    for s in cfg["services"]:
        s["credentials"] = {"apiKey": keys[s["id"]]}
    return cfg


env = load_env()
if not env.get("AIOSTREAMS_URL"):
    sys.exit("Set AIOSTREAMS_URL in .env to the AIOStreams instance you use, yours or one you trust "
             "(https://...): it gets your debrid keys.")
config = build_config()
services = ", ".join(s["id"] for s in config["services"])
if env.get("AIOSTREAMS_UUID") and env.get("AIOSTREAMS_PASSWORD"):
    api("PUT", {"config": config}, (env["AIOSTREAMS_UUID"], env["AIOSTREAMS_PASSWORD"]))
    print(f"AIOStreams: homeserver setup updated ({services}).")
else:
    password = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(32))
    data = api("POST", {"config": config, "password": password})
    set_env("AIOSTREAMS_UUID", data["uuid"])
    set_env("AIOSTREAMS_PASSWORD", password)
    set_env("AIOSTREAMS_MANIFEST_URL",
            f"{env['AIOSTREAMS_URL']}/stremio/{data['uuid']}/{data['encryptedPassword']}/manifest.json")
    print(f"AIOStreams: homeserver setup created ({services}). Next: make up")
