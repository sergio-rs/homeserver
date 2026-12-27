#!/usr/bin/env python3
"""Home Assistant's config before its first start: HA's own configuration.yaml defaults, and the http
settings that let TSDProxy in. TSDProxy sends X-Forwarded-For, and HA answers 400 to a proxy it doesn't
trust. Since 2026.11 those settings live in .storage/http: an http block in configuration.yaml is only
a trial there, reverted after five minutes unless someone confirms it in the UI. So they go straight
into the confirmed ("stable") config. Re-runnable: a stable config that already trusts a proxy stays.

The container runs as root and keeps .storage/http to itself (mode 600) from the first time it saves
it, so on a server where HA has started the server's user can't read that file. Then the same work is
done inside its container, which needs no ownership on the host, and a Home Assistant that was running
is restarted when something was written, since it reads these files only as it starts."""
import json
import runpy
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

CONTAINER = "homeassistant"

# What HA writes on a first start without a configuration.yaml (no themes folder), and the files it
# includes, which the UI's automation, script and scene editors write to. Then the packages folder,
# where the repo's local/homeassistant/ is mounted (stacks/home/compose.yaml).
DEFAULT = """# Loads default set of integrations. Do not remove.
default_config:

automation: !include automations.yaml
script: !include scripts.yaml
scene: !include scenes.yaml

# Your own packages, from local/homeassistant/ in the homeserver's folder (read only here).
homeassistant:
  packages: !include_dir_named packages
"""
INCLUDED = {"automations.yaml": "[]\n", "scripts.yaml": "", "scenes.yaml": ""}
# TSDProxy runs on the host's network and reaches HA from a Docker bridge gateway (as for Vikunja).
PROXY = {"use_x_forwarded_for": True, "trusted_proxies": ["172.16.0.0/12", "192.168.0.0/16", "10.0.0.0/8"]}
# The rest of a stored config, HA 2026.11's defaults (HTTP_STORAGE_SCHEMA({})), and its store version.
DEFAULT_HTTP = {"server_port": 8123, "cors_allowed_origins": ["https://cast.home-assistant.io"],
                "login_attempts_threshold": -1, "ip_ban_enabled": True, "ssl_profile": "intermediate_v6",
                "use_x_frame_options": True, "error": None, "error_message": None}
STORE = {"version": 3, "minor_version": 1, "key": "http"}
# The block this script used to add to configuration.yaml, which HA now ignores with a repair notice.
OLD_HTTP = """
# Written by scripts/home-prepare.py: https://ha.<tailnet> comes through TSDProxy.
http:
  use_x_forwarded_for: true
  trusted_proxies:
    - 172.16.0.0/12
    - 192.168.0.0/16
    - 10.0.0.0/8
"""


def prepare(folder):
    """Writes what's missing in folder; returns the names it wrote or changed."""
    folder.mkdir(parents=True, exist_ok=True)
    done = []
    # Read first: when the file is HA's own this fails before anything is written.
    http = folder / ".storage/http"
    store = json.loads(http.read_text()) if http.exists() else {
        **STORE, "data": {"stable": {**DEFAULT_HTTP, "created_at": datetime.now(timezone.utc).isoformat()},
                          "pending": None, "yaml_migration_done": False}}
    config = folder / "configuration.yaml"
    if not config.exists():
        config.write_text(DEFAULT)
        done.append("configuration.yaml")
        for name, text in INCLUDED.items():
            if not (folder / name).exists():
                (folder / name).write_text(text)
                done.append(name)
    elif OLD_HTTP in config.read_text():
        config.write_text(config.read_text().replace(OLD_HTTP, ""))
        done.append("configuration.yaml")
    stable = store["data"]["stable"]
    if not (stable.get("use_x_forwarded_for") and stable.get("trusted_proxies")):
        stable.update(PROXY)
        store["data"].update(pending=None, yaml_migration_done=True)
        http.parent.mkdir(exist_ok=True)
        http.write_text(json.dumps(store, indent=2) + "\n")
        done.append(".storage/http")
    return done


def in_container():
    """prepare() on Home Assistant's /config, as the container's root: in the running container or, while
    it is stopped (after ./homeserver down), in one made from its image for this alone. The names it
    wrote, or None when neither can run it."""
    for docker in (["docker", "exec", "-i", CONTAINER, "python3"],
                   ["docker", "compose", "run", "--rm", "--no-deps", "-T", "--entrypoint", "python3", CONTAINER]):
        try:
            r = subprocess.run([*docker, "-", "/config"], input=Path(__file__).read_text(), capture_output=True, text=True,
                               cwd=Path(__file__).resolve().parents[1])
        except FileNotFoundError:
            return None
        if not r.returncode:
            return json.loads(r.stdout)
    sys.stderr.write(r.stderr)
    return None


def run(folder):
    """prepare(folder), in the container when a file there is Home Assistant's own. Returns the
    names written and whether Home Assistant has to restart to read them."""
    try:
        return prepare(folder), False
    except PermissionError as error:
        done = in_container()
        if done is None:
            sys.exit(f"{error.filename} is Home Assistant's own file (root's), and it couldn't be changed from a container "
                     "of Home Assistant's either. Run: sudo ./scripts/home-prepare.py && make restart s=homeassistant")
        return done, bool(done)


def reload():
    """Restart Home Assistant when it runs, since it reads these files only as it starts. True when it did."""
    try:
        running = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", CONTAINER], capture_output=True, text=True)
        return running.stdout.strip() == "true" and not subprocess.run(["docker", "restart", CONTAINER], capture_output=True).returncode
    except FileNotFoundError:
        return False


if __name__ == "__main__":
    if sys.argv[1:]:  # in the container, read from stdin: python3 - /config
        print(json.dumps(prepare(Path(sys.argv[1]))))
        sys.exit()
    root = Path(__file__).resolve().parents[1]
    env = runpy.run_path(str(root / "scripts/arr-init.py"))["load_env"]()
    folder = Path(env["APPDATA_DIR"]) / "homeassistant"
    done, _ = run(folder)
    print((f"Home Assistant: wrote {', '.join(sorted(done))} in {folder}." if done
           else "Home Assistant's configuration is already in place.")
          + (" Restarted Home Assistant, so it reads it." if done and reload() else ""))
