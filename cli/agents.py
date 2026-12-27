"""The agents module: one memory for the AI assistants (Claude Code, Codex, OpenCode, Antigravity) on every
computer and on the server.

The memory is a folder in File sync (Syncthing): the server keeps it, with a year of old versions,
and each computer that joins gets a synced copy, always reachable at ~/.local/share/homeserver/agents.
Each assistant is set up only where it has run before, so none gets a folder it doesn't use.
Claude Code is pointed at it through its user settings: autoMemoryDirectory for the notes it writes,
and ~/.claude/CLAUDE.md and ~/.claude/rules as links into it, the same for each other account's
~/.claude-<name>. Codex, OpenCode and Google's Antigravity read the same
CLAUDE.md as their AGENTS.md, and a block in it tells assistants without a memory of their own to
read and write the notes there. The shared skills (skills/) are linked into ~/.claude/skills and,
for the other three, ~/.agents/skills. Claude Code settings every machine shares (claude/) are
merged into each one's own. Things for later go to the to-do lists (Vikunja), an MCP server in
all but Antigravity. docs/cli.md, "agents".
"""
import json
import os
import re
import shutil
import urllib.parse
import urllib.request
from pathlib import Path

import files

FOLDER_ID = "agents"
LABEL = "AI assistants' memory"
CONTAINER_PATH = "/var/syncthing/data/agents"  # the server's folder, as Syncthing (in Docker) sees it
LINKED = ("CLAUDE.md", "rules")  # in ~/.claude, linked into the shared folder
STABLE = Path(".local/share/homeserver/agents")  # under each home: the folder, or a link to it
IDEAS = "Ideas"
# Old versions of every changed or deleted file, kept up to a year (Syncthing's staggered versioning).
VERSIONING = {"type": "staggered", "params": {"maxAge": str(365 * 86400)}, "cleanupIntervalS": 3600}
BEGIN, END = "<!-- homeserver agents: kept up to date by ./homeserver agents connect -->", "<!-- /homeserver agents -->"
BLOCK = f"""{BEGIN}
## Shared memory and to-do lists

These instructions and one memory are shared by every computer and the server, and by every
assistant (Claude Code, Codex, OpenCode).

- Memory: `~/.local/share/homeserver/agents/memory`. Claude Code uses it as its own memory. Any other
  assistant: read its `MEMORY.md` index when you start, and the notes it points to when they matter.
  Save each new fact about the person, their preferences, decisions and projects as one Markdown file
  there, and add a one-line pointer to `MEMORY.md`. Update a note instead of adding a duplicate.
- Ideas, things for later and to-dos: a task in the to-do lists (Vikunja, through its MCP tools).
  Ideas go to the "Ideas" project, other tasks to the project they belong to. Not only in memory: a
  note about something pending also gets a task. Close the task when it's done or dropped.
{END}
"""


class Syncthing:
    """Syncthing's REST API with its API key."""

    def __init__(self, base, key, opener=urllib.request.urlopen):
        self.base, self.key, self.opener = base.rstrip("/"), key, opener

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-API-Key": self.key, "Content-Type": "application/json"})
        with self.opener(req, timeout=30) as r:
            text = r.read()
        return json.loads(text) if text else None

    def my_id(self):
        return self.call("GET", "/rest/system/status")["myID"]


def config_key(xml):
    match = re.search(r"<apikey>([^<]+)</apikey>", xml)
    if not match:
        raise RuntimeError("Syncthing has no API key yet: start it once first")
    return match.group(1)


def gui_base(xml):
    """Where Syncthing's page and API listen, from its config.xml (default 127.0.0.1:8384)."""
    gui = re.search(r"<gui\b([^>]*)>(.*?)</gui>", xml, re.S)
    address = re.search(r"<address>([^<]+)</address>", gui.group(2)).group(1) if gui else "127.0.0.1:8384"
    tls = gui and re.search(r'tls="true"', gui.group(1))
    host, _, port = address.rpartition(":")
    if host in ("0.0.0.0", "", "[::]"):
        host = "127.0.0.1"
    return f"{'https' if tls else 'http'}://{host}:{port}"


def local_config(home, environ):
    """This computer's own Syncthing config.xml, or None when Syncthing hasn't run here."""
    state = Path(environ.get("XDG_STATE_HOME") or home / ".local/state")
    config = Path(environ.get("XDG_CONFIG_HOME") or home / ".config")
    for folder in (state / "syncthing", config / "syncthing", home / "Library/Application Support/Syncthing"):
        if (folder / "config.xml").is_file():
            return folder / "config.xml"
    return None


def server_folder(env):
    return Path(env["APPDATA_DIR"]) / "syncthing/data/agents"


def server_syncthing(env, opener=urllib.request.urlopen):
    """The server's Syncthing (stacks/sync). Its page listens on 0.0.0.0 in the container, published on
    the host's 127.0.0.1 only."""
    path = Path(env["APPDATA_DIR"]) / "syncthing/config/config.xml"
    if not path.is_file():
        raise RuntimeError("File sync isn't running yet: ./homeserver up, then try again")
    xml = path.read_text()
    return Syncthing(gui_base(xml), config_key(xml), opener)


def ensure_device(st, device_id, name, addresses):
    """Add a device unless Syncthing knows it. True when it was added."""
    if any(d["deviceID"] == device_id for d in st.call("GET", "/rest/config/devices")):
        return False
    st.call("POST", "/rest/config/devices", {"deviceID": device_id, "name": name, "addresses": addresses,
                                             "autoAcceptFolders": False})
    return True


def ensure_folder(st, path, devices, versioning=None):
    """Create the shared folder, or share it with devices it lacks. Returns what changed, in words."""
    folder = next((f for f in st.call("GET", "/rest/config/folders") if f["id"] == FOLDER_ID), None)
    if folder is None:
        body = {"id": FOLDER_ID, "label": LABEL, "path": path, "type": "sendreceive", "ignorePerms": True,
                "devices": [{"deviceID": d} for d in devices]}
        if versioning:
            body["versioning"] = versioning
        st.call("POST", "/rest/config/folders", body)
        return [f"shared folder {path}"]
    have = {d["deviceID"] for d in folder["devices"]}
    new = [d for d in devices if d not in have]
    if new:
        st.call("PATCH", f"/rest/config/folders/{FOLDER_ID}",
                {"devices": folder["devices"] + [{"deviceID": d} for d in new]})
        return [f"shared the folder with {len(new)} more device(s)"]
    return []


def seed(folder):
    """The shared folder's starting files: an empty memory index and rules folder."""
    (folder / "rules").mkdir(parents=True, exist_ok=True)
    index = folder / "memory/MEMORY.md"
    if index.exists():
        return []
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text("")
    return [f"wrote {index}"]


def share(env, opener=urllib.request.urlopen):
    """Server side: the folder, seeded and shared through the server's Syncthing (with old versions kept)."""
    done = seed(server_folder(env))
    done += ensure_folder(server_syncthing(env, opener), CONTAINER_PATH, [], VERSIONING)
    return done


def pair(env, device_id, name, address, own_address="", opener=urllib.request.urlopen):
    """Server side, for `connect` on another computer (over SSH): let that device in and share the folder."""
    st = server_syncthing(env, opener)
    done = share(env, opener)
    if ensure_device(st, device_id, name, [address] if address else ["dynamic"]):
        done.append(f"added device {name}")
    done += ensure_folder(st, CONTAINER_PATH, [device_id])
    return {"device_id": st.my_id(), "address": own_address, "tailnet": env.get("TS_TAILNET", ""), "done": done}


# ---------- Claude Code on this computer ----------

def read_json(path):
    return json.loads(path.read_text()) if path.is_file() and path.read_text().strip() else {}


def read_jsonc(path):
    """read_json for a file that may have comments and trailing commas (OpenCode's)."""
    text = path.read_text() if path.is_file() else ""
    text = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or "", text, flags=re.S)
    text = re.sub(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])', lambda m: m.group(1) or "", text)
    return json.loads(text) if text.strip() else {}


def write_json(path, data):
    """Whole or not at all, keeping the file's mode (~/.claude.json holds tokens: 600 when new)."""
    files.write_whole(path, json.dumps(data, indent=2) + "\n")


def blank(path):
    """Empty, or only what connect itself writes (the block): a local copy may take its place."""
    text = path.read_text(errors="replace").strip()
    return not text or text == BLOCK.strip()


def wait_for_sync(st, server_id, timeout=120, sleep=None):
    """Until this computer's copy has what the server has, so linking doesn't race the first sync
    (two different CLAUDE.md files would be a conflict). False on timeout."""
    import time
    sleep = sleep or time.sleep
    for _ in range(max(1, timeout // 2)):
        connected = st.call("GET", "/rest/system/connections")["connections"].get(server_id, {}).get("connected")
        status = st.call("GET", f"/rest/db/status?folder={FOLDER_ID}")
        if connected and status.get("state") == "idle" and not status.get("needTotalItems") and status.get("globalTotalItems"):
            return True
        sleep(2)
    return False


def set_aside(path):
    """Rename to <name>.before-shared, or .before-shared-2 and on when an earlier one is there. Returns the new path."""
    kept, n = path.with_name(path.name + ".before-shared"), 1
    while kept.exists() or kept.is_symlink():
        n += 1
        kept = path.with_name(f"{path.name}.before-shared-{n}")
    path.rename(kept)
    return str(kept)


def merge_into(local, shared):
    """Move what's in local into shared without overwriting anything there. Returns the files kept aside."""
    aside = []
    if local.is_dir():
        shared.mkdir(parents=True, exist_ok=True)
        for item in sorted(local.iterdir()):
            aside += merge_into(item, shared / item.name)
        if not any(local.iterdir()):
            local.rmdir()
        return aside
    if not shared.exists():
        shared.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(local), str(shared))
    elif shared.read_bytes() == local.read_bytes() or not local.read_bytes().strip():
        local.unlink()
    elif blank(shared):
        shutil.move(str(local), str(shared))
    else:
        aside.append(set_aside(local))
    return aside


def codex_dir(home, environ):
    """Codex's folder (~/.codex, or CODEX_HOME), or None where it has never run."""
    path = Path(environ.get("CODEX_HOME") or home / ".codex").expanduser()
    return path if path.is_dir() else None


def opencode_dir(home, environ):
    """OpenCode's folder (~/.config/opencode, or under XDG_CONFIG_HOME), or None where it has never run."""
    path = Path(environ.get("XDG_CONFIG_HOME") or home / ".config").expanduser() / "opencode"
    return path if path.is_dir() else None


def antigravity_dir(home):
    """~/.gemini, where Antigravity (its CLI, app and editor) reads AGENTS.md, or None where it has never run.
    Gemini CLI uses the folder too but not that file, so the folder alone doesn't count."""
    return home / ".gemini" if any(home.glob(".gemini/antigravity*")) else None


def installed(home, environ):
    """The names of the assistants on this computer: connect touches only these."""
    found = (("Claude Code", claude_homes(home)), ("Codex", codex_dir(home, environ)), ("OpenCode", opencode_dir(home, environ)),
             ("Antigravity", antigravity_dir(home)))
    return [name for name, folder in found if folder]


def shown(path, home):
    return f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)


def claude_homes(home):
    """Each Claude Code on this computer, as (its folder, its .claude.json): ~/.claude, once it has run, and
    every ~/.claude-<name> another account runs from (CLAUDE_CONFIG_DIR), which keeps its .claude.json inside."""
    homes = [(home / ".claude", home / ".claude.json")] if (home / ".claude").is_dir() or (home / ".claude.json").is_file() else []
    homes += [(d, d / ".claude.json") for d in sorted(home.glob(".claude-*")) if (d / ".claude.json").is_file()]
    return homes


def link_claude(folder, claude_dir):
    """Point Claude Code at the shared folder. Returns (what changed, files kept aside)."""
    done, aside = [], []
    claude_dir.mkdir(parents=True, exist_ok=True)
    settings_path = claude_dir / "settings.json"
    settings = read_json(settings_path)
    memory = str(folder / "memory")
    if settings.get("autoMemoryDirectory") != memory:
        settings["autoMemoryDirectory"] = memory
        write_json(settings_path, settings)
        done.append(f"memory: {memory}")
    for name in LINKED:
        local, shared = claude_dir / name, folder / name
        if local.is_symlink() and local.resolve() == shared.resolve():
            continue
        if local.is_symlink():
            local.unlink()
        elif local.exists():
            kept = merge_into(local, shared)
            if local.exists():  # a folder with files that differ from the shared ones: kept whole
                kept = [set_aside(local)]
            aside += kept
        if name == "rules":
            shared.mkdir(parents=True, exist_ok=True)
        local.symlink_to(shared, target_is_directory=(name == "rules"))
        done.append(f"~/{claude_dir.name}/{name} → {shared}")
    return done, aside


def stable_link(folder, home):
    """~/.local/share/homeserver/agents, the path the instructions name, leads to the folder."""
    path = home / STABLE
    if path.resolve() == folder.resolve():
        return []
    if path.exists() and not path.is_symlink():
        raise RuntimeError(f"{path} is a folder of its own: move it away, or connect with --path {path}")
    if path.is_symlink():
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(folder, target_is_directory=True)
    return [f"~/{STABLE} → {folder}"]


def ensure_block(claude_md):
    """The shared CLAUDE.md carries BLOCK (memory and to-do lists), once and current; a section someone
    else wrote between the markers (not under BLOCK's heading) is left as it is."""
    text = claude_md.read_text() if claude_md.exists() else ""
    if BEGIN in text and END in text:
        if not text[text.index(BEGIN) + len(BEGIN):].lstrip("\n").startswith(BLOCK.splitlines()[1]):
            return []
        new = text[:text.index(BEGIN)] + BLOCK.rstrip("\n") + text[text.index(END) + len(END):]
    else:
        new = text.rstrip("\n") + ("\n\n" if text.strip() else "") + BLOCK
    if new == text:
        return []
    claude_md.write_text(new)
    return [f"memory and to-do lists explained in {claude_md}"]


def link_other_agents(folder, home, environ):
    """Codex's, OpenCode's and Antigravity's AGENTS.md → the shared CLAUDE.md, where each is installed. Returns
    (what changed, files kept aside)."""
    done, aside, target = [], [], folder / "CLAUDE.md"
    for own in filter(None, (codex_dir(home, environ), opencode_dir(home, environ), antigravity_dir(home))):
        local = own / "AGENTS.md"
        if local.exists() and local.resolve() == target.resolve():
            continue
        if local.is_symlink():
            local.unlink()
        elif local.exists():
            aside += merge_into(local, target)
        local.symlink_to(target)
        done.append(f"{shown(local, home)} → {target}")
    return done, aside


def link_skills(folder, home, environ):
    """Each shared skill (skills/<name>/SKILL.md) linked into every Claude Code's skills and, where
    another assistant is installed, ~/.agents/skills (all of them read it). Links to skills that left the
    shared folder go. Returns (what changed, own skills kept in place of a shared one)."""
    shared = (folder / "skills").resolve()
    skills = sorted(p for p in shared.iterdir() if (p / "SKILL.md").is_file()) if shared.is_dir() else []
    dirs = [Path(d.name) / "skills" for d, _ in claude_homes(home)]
    if codex_dir(home, environ) or opencode_dir(home, environ) or antigravity_dir(home):
        dirs.append(Path(".agents/skills"))
    done, kept = [], []
    for rel in dirs:
        local = home / rel
        if local.resolve() == shared:  # the whole folder is a link to the shared one already
            continue
        if local.is_dir():
            for link in local.iterdir():
                if link.is_symlink() and not link.exists() and Path(os.readlink(link)).parent == shared:
                    link.unlink()
                    done.append(f"~/{rel}/{link.name}: gone from the shared skills")
        for skill in skills:
            link = local / skill.name
            if link.is_symlink() and link.resolve() == skill:
                continue
            if link.exists() and not link.is_symlink():
                kept.append(str(link))
                continue
            if link.is_symlink():
                link.unlink()
            local.mkdir(parents=True, exist_ok=True)
            link.symlink_to(skill, target_is_directory=True)
            done.append(f"~/{rel}/{skill.name} → {skill}")
    return done, kept


def apply_claude_settings(folder, claude_dir, claude_json):
    """What every machine's Claude Code shares, from the folder's claude/ (published there by the
    owner's own setup): each key of claude/settings.json set in ~/.claude/settings.json, and each MCP
    server of claude/mcp.json added to ~/.claude.json unless one of that name is there (it may carry
    this machine's own token). Returns what changed."""
    done = []
    want = read_json(folder / "claude/settings.json")
    settings_path = claude_dir / "settings.json"
    settings = read_json(settings_path)
    keys = [k for k, v in want.items() if settings.get(k) != v]
    if keys:
        settings.update({k: want[k] for k in keys})
        write_json(settings_path, settings)
        done.append(f"Claude Code (~/{claude_dir.name}) settings from the shared folder: {', '.join(keys)}")
    want = read_json(folder / "claude/mcp.json").get("mcpServers", {})
    data = read_json(claude_json)
    servers = data.setdefault("mcpServers", {})
    new = [name for name in want if name not in servers]
    if new:
        servers.update({name: want[name] for name in new})
        write_json(claude_json, data)
        done.append(f"MCP servers for Claude Code (~/{claude_dir.name}): {', '.join(new)}")
    return done


def old_memories(claude_dir, folder):
    """Notes still in Claude Code's per-folder memories (~/.claude/projects/*/memory), not shared yet."""
    shared = (folder / "memory").resolve()
    return sorted(str(p) for p in claude_dir.glob("projects/*/memory/*.md")
                  if p.name != "MEMORY.md" and p.parent.resolve() != shared)


def vikunja_server(token, url):
    return {"type": "http", "url": f"{url}/api/v2/mcp", "headers": {"Authorization": f"Bearer {token}"}}


def has_vikunja(claude_json):
    return "vikunja" in read_json(claude_json).get("mcpServers", {})


def known_vikunja_token(home, environ, url):
    """The token an assistant here already uses for the to-do lists at url, so the others can share it; "" when
    none does. One for another address stays out: it would be sent to a server it isn't for."""
    import tomllib
    if not url:
        return ""
    found = [read_json(path).get("mcpServers", {}).get("vikunja", {}) for _, path in claude_homes(home)]
    codex, opencode = codex_dir(home, environ), opencode_dir(home, environ)
    if codex and (codex / "config.toml").is_file():
        found.append(tomllib.loads((codex / "config.toml").read_text()).get("mcp_servers", {}).get("vikunja", {}))
    for path in (opencode / "opencode.json", opencode / "opencode.jsonc") if opencode else ():
        try:
            found.append(read_jsonc(path).get("mcp", {}).get("vikunja", {}))
        except json.JSONDecodeError:
            pass  # OpenCode can't read it either.
    headers = [e.get("headers") or e.get("http_headers") or {} for e in found if e.get("url", "").startswith(url + "/")]
    return next((t for h in headers if (t := h.get("Authorization", "").removeprefix("Bearer ").strip())), "")


def add_vikunja(claude_json, token, url):
    data = read_json(claude_json)
    data.setdefault("mcpServers", {})["vikunja"] = vikunja_server(token, url)
    write_json(claude_json, data)


def add_vikunja_codex(config_toml, token, url):
    """[mcp_servers.vikunja] in Codex's config.toml, unless it has one. True when added."""
    import tomllib
    text = config_toml.read_text() if config_toml.exists() else ""
    if "vikunja" in tomllib.loads(text).get("mcp_servers", {}):
        return False
    block = (f'[mcp_servers.vikunja]\nurl = {json.dumps(url + "/api/v2/mcp")}\n'
             f'http_headers = {{ Authorization = {json.dumps("Bearer " + token)} }}\n')
    files.write_whole(config_toml, text.rstrip("\n") + ("\n\n" if text.strip() else "") + block, 0o600)
    return True


def add_vikunja_opencode(config_dir, token, url):
    """mcp.vikunja in OpenCode's opencode.json(c), unless it has one. True when added, None when the
    file has comments (rewriting it would drop them)."""
    path = next((config_dir / n for n in ("opencode.json", "opencode.jsonc") if (config_dir / n).exists()),
                config_dir / "opencode.json")
    try:
        if any("vikunja" in read_jsonc(config_dir / n).get("mcp", {}) for n in ("opencode.json", "opencode.jsonc")):
            return False
        data = read_json(path)
    except json.JSONDecodeError:
        return None
    # oauth false: with a 401 OpenCode would otherwise wait for an OAuth sign-in instead of the header.
    data.setdefault("mcp", {})["vikunja"] = {"type": "remote", "url": f"{url}/api/v2/mcp", "oauth": False,
                                             "headers": {"Authorization": f"Bearer {token}"}}
    write_json(path, data)
    return True


def add_mcp_everywhere(home, token, url, environ):
    """The to-do lists in every installed assistant that lacks them. Returns (what changed, what to do by hand)."""
    done, manual = [], []
    for claude_dir, claude_json in claude_homes(home):
        if not has_vikunja(claude_json):
            add_vikunja(claude_json, token, url)
            done.append(f"to-do lists in Claude Code (~/{claude_dir.name}): {url}")
    codex, opencode = codex_dir(home, environ), opencode_dir(home, environ)
    if codex and add_vikunja_codex(codex / "config.toml", token, url):
        done.append("to-do lists in Codex")
    if opencode:
        added = add_vikunja_opencode(opencode, token, url)
        if added:
            done.append("to-do lists in OpenCode")
        elif added is None:
            manual.append("OpenCode's config has comments, so I left it: add an mcp entry \"vikunja\" "
                          f"(type remote, url {url}/api/v2/mcp, an Authorization header) by hand")
    return done, manual


def ensure_ideas(token, url, opener=urllib.request.urlopen):
    """The "Ideas" project in the to-do lists. True when it was created."""
    def call(method, path, body=None):
        req = urllib.request.Request(url + path, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with opener(req, timeout=30) as r:
            return json.loads(r.read() or b"null")
    found = call("GET", "/api/v1/projects?" + urllib.parse.urlencode({"s": IDEAS})) or []
    if any(p["title"].lower() == IDEAS.lower() for p in found):
        return False
    call("PUT", "/api/v1/projects", {"title": IDEAS, "description": "Ideas and things for later, from you and your AI assistants."})
    return True
