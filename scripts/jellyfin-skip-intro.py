#!/usr/bin/env python3
"""Netflix-style "Skip Intro" in Jellyfin: install the plugins that find intros and credits.

- Chapter Segments Provider turns chapters named like "Opening"/"OP"/"Title Sequence" into Intro
  segments, "Credits"/"Ending"/"ED" into Outro and "Preview" into Preview.
- SkipMe.db (from the Intro Skipper repository) downloads intro and credits times that other
  people shared, matched by TVDB/TMDB ID and file length, for files without useful chapters. It
  reads no files; the IDs of the library's titles go to the SkipMe.db service. Sharing back is off.

The web player then offers to skip intros and outros (its default).

Re-runnable: adds the repository and installs whatever is missing, restarts Jellyfin if an
install is waiting for one (playback stops for about a minute), syncs SkipMe.db, then starts the
media segment scan, which otherwise runs every 12 hours. Talks to Jellyfin at its own address on
the Docker network (the host may not resolve its tailnet name) with JELLYFIN_API_KEY.
"""
import json
import runpy
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
container_ip = runpy.run_path(str(ROOT / "scripts/arr-init.py"))["container_ip"]
CHAPTERS = "Chapter Segments Provider"
SKIPME = "SkipMe.db"
# Plugin name → the repository it comes from (None: Jellyfin's own, already configured).
PLUGINS = {CHAPTERS: None, SKIPME: ("Intro Skipper", "https://intro-skipper.org/manifest.json")}
SCAN_TASK = "TaskExtractMediaSegments"
SKIPME_TASK = "SkipMeDaily"
# The plugin's default intro pattern plus South Park's "Title Sequence" chapter.
INTRO_PATTERN = "intro|opening|^OP$|title sequence"


def load_env():
    env = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()  # ./homeserver writes '…' around a value with a space
            env[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] == "'" else v.strip('"')
    return env


def jellyfin_url():
    """Jellyfin's own address on the Docker network: the host may not resolve its tailnet name."""
    return f"http://{container_ip('jellyfin')}:8096"


class Jellyfin:
    def __init__(self, base, api_key):
        self.base = base
        self.auth = f'MediaBrowser Token="{api_key}"'

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"{self.base}{path}", data=data, method=method,
                                     headers={"Authorization": self.auth, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None

    def wait_up(self):
        for _ in range(60):
            try:
                if not self.call("GET", "/System/Info")["IsShuttingDown"]:
                    return
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(5)
        sys.exit(f"{self.base} did not come back")


def latest_version(packages, abi, name):
    """The plugin's newest version built for this server's ABI (12.x.y → targetAbi 12.x.y.0)."""
    package = next((p for p in packages if p["name"] == name), None)
    if package is None:
        sys.exit(f"{name} isn't in any plugin repository (Dashboard → Plugins → Repositories).")
    server = tuple(int(n) for n in abi.split("."))
    for version in package["versions"]:  # newest first
        if tuple(int(n) for n in version["targetAbi"].split("."))[:3] <= server:
            return package["guid"], version
    sys.exit(f"No {name} version targets Jellyfin {abi} or older.")


def plugin_state(plugins, name):
    """'missing', 'restart' (installed, waiting for a restart), 'active', or Jellyfin's status
    when it's broken (Malfunctioned, NotSupported, Disabled...). After an update the old version
    stays listed as Superseded next to the new one."""
    statuses = {p["Status"] for p in plugins if p["Name"] == name} - {"Superseded", "Deleted"}
    for status in ("Active", "Restart"):
        if status in statuses:
            return status.lower()
    return statuses.pop() if statuses else "missing"


def with_repositories(repos, wanted):
    """The repository list with the wanted (name, url) pairs added, or None if none is missing."""
    have = {r["Url"] for r in repos}
    missing = [{"Name": n, "Url": u, "Enabled": True} for n, u in wanted if u not in have]
    return repos + missing if missing else None


def run_task(jf, task, timeout=1800):
    jf.call("POST", f"/ScheduledTasks/Running/{task['Id']}")
    for _ in range(timeout // 5):
        time.sleep(5)
        if jf.call("GET", f"/ScheduledTasks/{task['Id']}")["State"] == "Idle":
            return
    sys.exit(f"{task['Name']} is still running after {timeout // 60} minutes.")


def install(jf, name):
    abi = jf.call("GET", "/System/Info")["Version"]
    guid, version = latest_version(jf.call("GET", "/Packages"), abi, name)
    q = urllib.parse.urlencode({"assemblyGuid": guid, "version": version["version"],
                                "repositoryUrl": version["repositoryUrl"]})
    jf.call("POST", f"/Packages/Installed/{urllib.parse.quote(name)}?{q}")
    for _ in range(60):  # the download runs in the background
        time.sleep(2)
        if plugin_state(jf.call("GET", "/Plugins"), name) != "missing" or name in {
                i["Name"] for i in jf.call("GET", "/System/Info")["CompletedInstallations"]}:
            break
    else:
        sys.exit(f"{name} didn't finish installing: check Dashboard → Plugins and the Jellyfin log.")
    print(f"Installed {name} {version['version']}.")


def main():
    env = load_env()
    jf = Jellyfin(jellyfin_url(), env["JELLYFIN_API_KEY"])
    jf.wait_up()

    have = jf.call("GET", "/Repositories")
    repos = with_repositories(have, [r for r in PLUGINS.values() if r])
    if repos:
        jf.call("POST", "/Repositories", repos)
        print("Added plugin repositories: " + ", ".join(r["Name"] for r in repos[len(have):]))

    restart = False
    for name in PLUGINS:
        state = plugin_state(jf.call("GET", "/Plugins"), name)
        if state == "missing":
            install(jf, name)
            restart = True
        elif state == "restart":
            restart = True
        elif state != "active":
            sys.exit(f"{name} is {state}: check Dashboard → Plugins and the Jellyfin log.")
    if restart:
        print("Restarting Jellyfin to load the plugins...")
        jf.call("POST", "/System/Restart")
        time.sleep(10)
        jf.wait_up()
    plugins = jf.call("GET", "/Plugins")
    for name in PLUGINS:
        if plugin_state(plugins, name) != "active":
            sys.exit(f"{name} didn't load: check Dashboard → Plugins and the Jellyfin log.")

    chapters_id = next(p["Id"] for p in plugins if p["Name"] == CHAPTERS and p["Status"] == "Active")
    config = jf.call("GET", f"/Plugins/{chapters_id}/Configuration")
    if config["CustomMappingIntro"] != INTRO_PATTERN:
        jf.call("POST", f"/Plugins/{chapters_id}/Configuration", dict(config, CustomMappingIntro=INTRO_PATTERN))
        print(f"Intro chapters: {INTRO_PATTERN}")

    tasks = jf.call("GET", "/ScheduledTasks")
    print("Syncing SkipMe.db (at most once every 8 hours)...")
    run_task(jf, next(t for t in tasks if t["Key"] == SKIPME_TASK))
    print("Scanning for media segments...")
    run_task(jf, next(t for t in tasks if t["Key"] == SCAN_TASK))
    print("Done: Skip Intro / Skip Credits wherever chapters or SkipMe.db have the times.")


if __name__ == "__main__":
    main()
