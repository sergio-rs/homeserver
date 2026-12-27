"""What runs on the server and what each thing needs: the status board that ./homeserver panel draws
and that a website can publish, from one list.

The list is each module's [[parts]] and [[providers]] in its module.toml (docs/cli.md, "The status
board"), plus the person's own in local/status.toml. A part is a row of the board: a name, the
containers behind it (or a folder that must be a mount), and the ids of what it needs. A provider is
something outside the server that parts need, with an address that says whether it answers.

    board(modules, env, root)            the list, as {"groups": [(group, [part])], "providers": [...]}
    lights(board, containers, profiles)  each part's state from Docker's container list
    explain(services, providers)         marks each part held back by something it needs ("waits")
    check_providers(...)                 asks each provider's address, at most every CHECK_EVERY
    read_host(env), host(raw, last)      CPU, memory, disks, temperature and the last backup
"""
import glob
import http.client
import json
import os
import re
import runpy
import shutil
import socket
import subprocess
import threading
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

GROUPS = ("Media", "Photos", "Passwords", "Tasks", "Money", "Home", "System")  # their order on the board
ORDER = ("down", "warn", "ok", "off")
CHECK_EVERY = 120   # s between two questions to the same provider
CHECK_TIMEOUT = 4   # s a provider has to answer
PART_KEYS = {"id", "group", "name", "containers", "mount", "key", "needs"}
PROVIDER_KEYS = {"id", "name", "check", "env"}
SOCKET = "/var/run/docker.sock"


def expand(text, env):
    return re.sub(r"\$\{(\w+)\}", lambda m: env.get(m.group(1), ""), text)


def read_own(root):
    """(what local/status.toml holds, each thing wrong in it in words that follow the file's name);
    ({}, []) without the file."""
    path = Path(root) / "local" / "status.toml"
    if not path.is_file():
        return {}, []
    try:
        own = tomllib.loads(path.read_text())
    except (OSError, ValueError) as error:
        return {}, [f"can't be read: {error}"]
    text, ids = (lambda v: isinstance(v, str)), (lambda v: isinstance(v, list) and all(isinstance(i, str) for i in v))
    kinds = {"containers": (ids, 'a list of names, like ["samba"]'), "needs": (ids, 'a list of ids, like ["network"]')}
    wrong = []
    for table, known, required in (("parts", PART_KEYS, ("id", "group", "name")), ("providers", PROVIDER_KEYS, ("id", "name"))):
        entries = own.get(table, [])
        if not (isinstance(entries, list) and all(isinstance(entry, dict) for entry in entries)):
            wrong.append(f"{table} must be [[{table}]] tables")
            continue
        for number, entry in enumerate(entries, 1):
            what = f"[[{table}]] {entry['id']}" if text(entry.get("id")) else f"[[{table}]] number {number}"
            if unknown := sorted(set(entry) - known):
                wrong.append(f"{what} has keys no {table[:-1]} has: {', '.join(unknown)}")
            wrong += [f"{what} has no {key}" for key in required if key not in entry]
            wrong += [f"{what}: {key} must be {kinds.get(key, (text, 'text in quotes'))[1]}" for key in sorted(set(entry) & known)
                      if not kinds.get(key, (text,))[0](entry[key])]
    for table, right, kind in (("names", text, "a name in quotes"), ("needs", ids, kinds["needs"][1])):
        if not isinstance(own.get(table, {}), dict):
            wrong.append(f"{table} must be a [{table}] table")
        else:
            wrong += [f"[{table}] {key} must be {kind}" for key, value in own.get(table, {}).items() if not right(value)]
    return own, wrong


def board(modules, env, root):
    """The parts by group and the providers. A part's container is "name" (it runs with its module)
    or "profile/name" (with one of the module's extras). local/status.toml adds parts (their
    containers "profile/name", or "name": always) and providers, more needs for a part ([needs]) and
    other names ([names], by id or by group). A mistake in that file is a ValueError that names it."""
    parts, providers = [], []
    for module, m in modules.items():
        base = "" if m.get("always") else module
        for p in m.get("parts", []):
            members = [c.split("/") if "/" in c else [base, c] for c in p.get("containers", [])]
            parts.append({**p, "containers": members, "profile": base})
        providers += m.get("providers", [])
    own, wrong = read_own(root)
    if wrong:
        raise ValueError(f"local/status.toml {wrong[0]}" if wrong[0].startswith("can't") else f"local/status.toml: {'; '.join(wrong)}")
    for p in own.get("parts", []):
        members = [c.split("/") if "/" in c else ["", c] for c in p.get("containers", [])]
        parts.append({**p, "containers": members, "profile": ""})
    names = own.get("names", {})
    for p in parts:
        p["needs"] = list(dict.fromkeys([*p.get("needs", []), *own.get("needs", {}).get(p["id"], [])]))
    # A provider is listed while its key is set (env) and a part of a module that is on needs it.
    profiles = set(env.get("COMPOSE_PROFILES", "").split(","))
    wanted = {n for p in parts if not p["profile"] or p["profile"] in profiles for n in p["needs"]}
    providers = [p for p in providers + own.get("providers", [])
                 if p["id"] in wanted and (not p.get("env") or env.get(p["env"]))]
    known = {p["id"] for p in parts} | {p["id"] for p in providers}
    for p in parts:
        p["needs"] = [n for n in p["needs"] if n in known and n != p["id"]]
        p["name"] = names.get(p["id"], p["name"])
        if "mount" in p:
            p["mount"] = expand(p["mount"], env)
        if "key" in p and not all(env.get(name) for name in re.findall(r"\$\{(\w+)\}", p["key"])):
            del p["key"]  # its folder isn't known here: nothing to say about the key
        elif "key" in p:
            p["key"] = expand(p["key"], env)
    groups = list(dict.fromkeys([*GROUPS, *(p["group"] for p in parts)]))
    return {"groups": [(names.get(g, g), [p for p in parts if p["group"] == g]) for g in groups
                       if any(p["group"] == g for p in parts)],
            "providers": [{"id": p["id"], "name": names.get(p["id"], p["name"]), "check": p.get("check", "")}
                          for p in providers]}


def health(container):
    """A container's health as Docker lists it; older Dockers say it only in the status text."""
    return (container.get("Health") or {}).get("Status") or next(
        (word for word in ("unhealthy", "starting", "healthy") if f"({word})" in container.get("Status", "")
         or f"(health: {word})" in container.get("Status", "")), "")


def container_state(container, profile, profiles):
    if profile and profile not in profiles:
        return "off"
    if not container:
        return "down"
    if container["State"] == "restarting":
        return "warn"
    if container["State"] != "running":
        return "down"
    return "warn" if health(container) in ("unhealthy", "starting") else "ok"


def worst(states):
    """A group of states as one: the worst of those not off; off when all are."""
    on = [s for s in states if s != "off"] or ["off"]
    return min(on, key=ORDER.index)


def no_key(path):
    """Whether the file a part's key is kept in is missing or empty. One this user can't look at says nothing."""
    if not path:
        return False
    try:
        return not os.stat(path).st_size
    except FileNotFoundError:
        return True
    except OSError:
        return False


def part_state(part, containers, profiles, mounted=os.path.ismount):
    """(state, why it isn't ok) of one part: its worst container, or its folder being a mount. With a
    key file that is missing or empty, a part that is on is down: its containers run, and do nothing."""
    if "mount" in part:
        if part["profile"] and part["profile"] not in profiles:
            return "off", ""
        return ("ok", "") if mounted(part["mount"]) else ("down", "not mounted")
    states = [(container_state(containers.get(name), profile, profiles), containers.get(name))
              for profile, name in part["containers"]]
    state = worst([s for s, _ in states])
    if state != "off" and no_key(part.get("key", "")):
        return "down", "no key yet"
    seen = next((c for s, c in states if s == state), None)
    note = {"ok": "", "off": ""}.get(state, "missing" if not seen else "restarting" if seen["State"] == "restarting"
                                     else health(seen) if seen["State"] == "running" else "stopped")
    return state, note


def lights(listed, containers, profiles, mounted=os.path.ismount):
    """[{name, state, parts: [{id, name, state, needs, note?}]}] for the board's groups."""
    services = []
    for group, parts in listed["groups"]:
        shown = []
        for part in parts:
            state, note = part_state(part, containers, profiles, mounted)
            shown.append({"id": part["id"], "name": part["name"], "state": state, "needs": part["needs"],
                          **({"note": note} if note else {})})
        services.append({"name": group, "state": worst([p["state"] for p in shown]), "parts": shown})
    return services


def explain(services, providers=()):
    """Adds "waits" to each part that is on and needs, directly or through others, something that is
    down: the ids where the trouble starts (a part or a provider that is down with all it needs well)."""
    nodes = {p["id"]: p for g in services for p in g["parts"]} | {p["id"]: {**p, "needs": []} for p in providers}
    causes = {}

    def roots(node_id, path=()):
        if node_id in causes:
            return causes[node_id]
        found = []
        for need in nodes[node_id].get("needs", []):
            if need not in nodes or need in path:
                continue
            below = roots(need, (*path, node_id))
            found += below or ([need] if nodes[need]["state"] == "down" else [])
        causes[node_id] = list(dict.fromkeys(found))
        return causes[node_id]

    for group in services:
        for part in group["parts"]:
            part.pop("waits", None)
            if part["state"] != "off" and (found := roots(part["id"])):
                part["waits"] = found
    return services


def docker_get(address=None):
    """GET one path of the Docker API on its Unix socket (DOCKER_HOST's, or Docker's own)."""
    address = address or os.environ.get("DOCKER_HOST", "").removeprefix("unix://") or SOCKET

    def get(path):
        connection = http.client.HTTPConnection("localhost", timeout=10)
        connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.sock.settimeout(10)
        try:
            connection.sock.connect(address)
            connection.request("GET", path)
            return json.load(connection.getresponse())
        finally:
            connection.close()
    return get


def answers(url, timeout=CHECK_TIMEOUT):
    """Whether an address answers at all: any HTTP status counts, a refusal as much as a page."""
    try:
        urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "homeserver"}), timeout=timeout).close()
    except urllib.error.HTTPError as error:
        error.close()
        return error.code < 500
    except (OSError, ValueError):
        return False
    return True


def check_providers(providers, cache, now, ask=answers):
    """[{id, name, state}]: ok, down, or unknown for one without an address. cache is {id: [state, when]},
    updated; a provider is asked again once its answer is CHECK_EVERY old, all of them at once."""
    due = [p for p in providers if p.get("check") and now - cache.get(p["id"], ["", -CHECK_EVERY])[1] >= CHECK_EVERY]

    def one(provider):
        cache[provider["id"]] = ["ok" if ask(provider["check"]) else "down", now]

    threads = [threading.Thread(target=one, args=(p,), daemon=True) for p in due]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(CHECK_TIMEOUT + 1)
    return [{"id": p["id"], "name": p["name"], "state": cache.get(p["id"], ["unknown"])[0]} for p in providers]


def last_remote_backup(env):
    """When Backrest's newest backup to media-drive finished, by its own record: with that repository on
    another machine (BACKUP_REMOTE_URL) there is no folder to look at. None when it doesn't answer."""
    offsite = runpy.run_path(str(Path(__file__).resolve().parent.parent / "scripts/offsite-backup.py"))
    try:
        found = offsite["backrest"]("GetOperations", {"selector": {}, "lastN": 200}, env, timeout=5)
        ended = offsite["last_copy"]([o for o in found.get("operations", []) if o.get("repoId") == "media-drive"])
    except (OSError, ValueError, KeyError, StopIteration, IndexError, subprocess.SubprocessError):
        return None
    return ended and int(ended)


def last_backup(env):
    """When the newest backup was made, as a Unix time: the newest change in a restic repository's
    snapshots folder under BACKUP_DIR or BACKUP_DRIVE_DIR. None when there is none to read."""
    if env.get("BACKUP_REMOTE_URL"):
        return last_remote_backup(env)
    times = []
    for key in ("BACKUP_DIR", "BACKUP_DRIVE_DIR"):
        base = env.get(key)
        for folder in (glob.glob(f"{glob.escape(base)}/restic/snapshots") + glob.glob(f"{glob.escape(base)}/restic/*/snapshots")
                       if base else []):
            try:
                times.append(os.stat(folder).st_mtime)
            except OSError:
                pass
    return int(max(times)) if times else None


def read_host(env, proc="/proc", sys_="/sys"):
    """The raw readings: /proc's counters, the hottest sensor, and the disks the server's folders are
    on (the backup disk is "missing" while BACKUP_DRIVE_DIR is no mount)."""
    raw = {}
    for name in ("stat", "meminfo", "uptime", "loadavg"):
        try:
            raw[name] = Path(proc, name).read_text()
        except OSError:
            pass
    temps = []
    for zone in glob.glob(f"{sys_}/class/thermal/thermal_zone*/temp"):
        try:
            temps.append(int(Path(zone).read_text()) / 1000)
        except (OSError, ValueError):
            pass
    raw["temp"] = max(temps, default=None)
    seen, disks = set(), []
    for name, folder in (("Disk", "/"), ("Apps disk", env.get("APPDATA_DIR")), ("Media disk", env.get("MEDIA_DRIVE")),
                         ("Backup disk", env.get("BACKUP_DRIVE_DIR"))):
        if not folder:
            continue
        if name == "Backup disk" and not os.path.ismount(folder):
            disks.append({"name": name, "state": "missing"})
            continue
        try:
            device, usage = os.stat(folder).st_dev, shutil.disk_usage(folder)
        except OSError:
            continue
        if device not in seen:
            seen.add(device)
            disks.append({"name": name, "state": "ok", "total": usage.total, "free": usage.free})
    raw["disks"] = disks
    return raw


def cpu_counters(stat):
    """(all the CPU time, the idle part of it) from /proc/stat's first line."""
    cpu = [int(n) for n in stat.splitlines()[0].split()[1:]]
    return sum(cpu), cpu[3] + cpu[4]


def host(raw, last=None):
    """The host's numbers from read_host's readings; cpu_pct is since last (an earlier cpu_counters),
    or since the machine started without one. A reading that is missing leaves its number out."""
    numbers = {"disks": raw.get("disks", [])}
    if "stat" in raw:
        total, idle = cpu_counters(raw["stat"])
        last_total, last_idle = last if last and last[0] <= total else (0, 0)
        numbers["cpu_pct"] = round(100 * (1 - (idle - last_idle) / max(total - last_total, 1)))
        numbers["cores"] = len(re.findall(r"^cpu\d+ ", raw["stat"], re.M))
    if "meminfo" in raw:
        kb = {line.split(":")[0]: int(line.split()[1]) * 1024 for line in raw["meminfo"].splitlines() if ":" in line}
        numbers["memory"] = {"total": kb["MemTotal"], "available": kb["MemAvailable"]}
        if kb.get("SwapTotal"):
            numbers["swap"] = {"total": kb["SwapTotal"], "available": kb["SwapFree"]}
    if "uptime" in raw:
        numbers["uptime_s"] = round(float(raw["uptime"].split()[0]))
    if "loadavg" in raw:
        numbers["load"] = float(raw["loadavg"].split()[0])
    if raw.get("temp") is not None:
        numbers["temp_c"] = round(raw["temp"])
    return numbers
