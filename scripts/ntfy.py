"""Phone notifications for the host scripts, through the ntfy container. See docs/runbook.md
"Phone alerts and monitoring" for the groups.

    ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
    ntfy["send"](ntfy["message"]("Decypharr ran out of memory", "…", priority=4))

Groups, each its own topic so the ntfy app can ring them differently:
- problems (NTFY_TOPIC): something is broken now; its "back" message replaces it.
- todo (NTFY_TODO_TOPIC): needs you when you have time, nothing broken yet: a deploy's step left,
  downloads to sort out, a container that keeps running out of memory.
- log (NTFY_LOG_TOPIC): routine and fixed-by-itself events: deploys, restarts, boots.
- media (NTFY_MEDIA_TOPIC): what's new in the library.
- family (NTFY_JELLYFIN_TOPIC): the people Jellyfin is shared with.
- agents (NTFY_AGENTS_TOPIC): the coding agents' updates.
- pet (NTFY_PET_TOPIC): a pet feeder's meals and problems (scripts/feeder-watch.py).

A script of your own can send to a group of its own: group="garden" goes to the topic in
NTFY_GARDEN_TOPIC, empty: homeserver-garden.

Bodies are Markdown: "- " lines for lists, **bold** for a section's name.

Priorities: 5 playback broken now, 4 needs you today, 3 worth knowing, 2 fixed or quiet, 1 no sound.
"""
import json
import subprocess
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GROUPS = {"problems": ("NTFY_TOPIC", "homeserver"), "todo": ("NTFY_TODO_TOPIC", "homeserver-todo"),
          "log": ("NTFY_LOG_TOPIC", "homeserver-log"),
          "media": ("NTFY_MEDIA_TOPIC", "homeserver-media"), "family": ("NTFY_JELLYFIN_TOPIC", "homeserver-jellyfin"),
          "agents": ("NTFY_AGENTS_TOPIC", "homeserver-agents"), "pet": ("NTFY_PET_TOPIC", "homeserver-pet")}


# Container names as the phone shows them.
NAMES = {"decypharr": "Decypharr", "jellyfin": "Jellyfin", "sonarr": "Sonarr", "radarr": "Radarr",
         "prowlarr": "Prowlarr", "bazarr": "Bazarr", "seerr": "Seerr", "navidrome": "Navidrome",
         "arr-recovery": "arr-recovery", "arr-agent": "the download agent", "torznab-torrentio": "the search adapter",
         "immich-server": "Immich", "immich-machine-learning": "Immich's face search", "backrest": "Backrest",
         "uptime-kuma": "Uptime Kuma", "ntfy": "ntfy", "homepage": "Homepage", "tsdproxy": "TSDProxy",
         "amule": "aMule", "vaultwarden": "Vaultwarden", "vaultwarden-backup": "the password backups",
         "sure-backup": "the money backups", "beszel": "Beszel", "flaresolverr": "FlareSolverr"}


def name(container):
    return NAMES.get(container, container)


def names(containers):
    """"Sonarr, Radarr and Jellyfin"."""
    shown = [name(c) for c in containers]
    return ", ".join(shown[:-1]) + " and " + shown[-1] if len(shown) > 1 else "".join(shown)


def duration(seconds):
    """"2 min", "3 h 20 min", "2 days"."""
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 48 * 60:
        h, m = divmod(minutes, 60)
        return f"{h} h {m} min" if m else f"{h} h"
    return f"{round(minutes / 1440)} days"


def load_env(path=ROOT / ".env"):
    """.env as a dict, each value without the quotes around it: ./homeserver env set writes '…' around
    a value with a space."""
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return {}

    def bare(value):
        value = value.strip().strip('"')
        return value[1:-1] if len(value) > 1 and value[0] == value[-1] == "'" else value
    return {k.strip(): bare(v) for k, v in (l.split("=", 1) for l in lines if "=" in l
                                           and not l.lstrip().startswith("#"))}


def topic(group, env):
    """A group that isn't in GROUPS is the server's own: "pet-door" has NTFY_PET_DOOR_TOPIC, empty:
    homeserver-pet-door."""
    key, default = GROUPS.get(group) or (f"NTFY_{group.upper().replace('-', '_')}_TOPIC", f"homeserver-{group}")
    return env.get(key) or default


def link(service, path="", env=None):
    """The tailnet address of a service ("sonarr", "/activity/queue"), None without TS_TAILNET."""
    tailnet = (env if env is not None else load_env()).get("TS_TAILNET")
    return f"https://{service}.{tailnet}{path}" if tailnet else None


def message(title, body, priority=3, group="problems", tags=(), click=None, sequence=None):
    """One notification. sequence: an id that a later message with the same id replaces (its
    "back" message), in the same group."""
    m = {"title": title, "message": body, "priority": priority, "group": group, "tags": list(tags)}
    if click:
        m["click"] = click
    if sequence:
        m["sequence_id"] = sequence
    return m


def container_ip(container):
    return subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}",
                           container], capture_output=True, text=True, check=True).stdout.split()[0]


def ntfy_url():
    return f"http://{container_ip('ntfy')}:8080/"


def markdown(text):
    """The body as the ntfy app's Markdown: "- " lines become a list, **bold** is bold, and each
    line break stays one (Markdown would join two lines into one paragraph)."""
    out = []
    for line in text.split("\n"):
        item = line.lstrip().startswith(("- ", "* "))
        if line.strip() and not item and out and out[-1].lstrip().startswith(("- ", "* ")):
            out.append("")  # a line after a list would join its last item
        out.append(line.rstrip() + "  " if line.strip() else "")
    return "\n".join(out).rstrip()


def payload(m, env):
    body = {k: v for k, v in m.items() if k != "group" and v not in (None, [])}
    body["topic"] = topic(m.get("group", "problems"), env)
    if body.get("message"):
        body["message"], body["markdown"] = markdown(body["message"]), True
    return body


def send(m, env=None, url=None):
    """Publish one message() (raises OSError or CalledProcessError when ntfy can't take it)."""
    env = env if env is not None else load_env()
    request = urllib.request.Request(url or ntfy_url(), data=json.dumps(payload(m, env)).encode(),
                                     headers={"Content-Type": "application/json"})
    urllib.request.urlopen(request, timeout=10).close()
