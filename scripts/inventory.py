#!/usr/bin/env python3
"""docs/inventory.md: what the compose files and module.toml say the server runs, as tables and diagrams.

    scripts/inventory.py           write the page again, after changing stacks/ or compose.yaml
    scripts/inventory.py --check   exit 1 and say what changed when the page is stale (tests/test_inventory.py)

Docker Compose reads the YAML (`docker compose config`), not a parser of ours: the stacks are full of
anchors, merged keys and short and long forms of the same thing, which only Compose resolves the way the
server does. It runs without filling in the variables, so the page is the same on every machine and names a
folder as .env does. Image versions are left out: Renovate changes them every week.
"""
import argparse
import difflib
import json
import re
import runpy
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "docs/inventory.md"
CROWD = 6  # a container on more networks than this is named under the diagram: its lines would hide the others
HOST = "host"  # Compose's name for a container without a network of its own: it uses the server's


@dataclass(frozen=True)
class Container:
    name: str
    module: str
    extras: tuple      # the extras that start it, when its module alone doesn't
    image: str
    networks: tuple    # or (HOST,)
    borrows: str       # the container whose network it uses instead of one of its own
    ports: tuple       # (port/protocol, the address it answers on)
    address: str       # its name in the tailnet, from TSDProxy's label or its own Tailscale
    writes: tuple
    reads: tuple


# ---------- reading ----------

def compose_config():
    command = ["docker", "compose", "-f", "compose.yaml", "--env-file", ".env.example", "--profile", "*",
               "config", "--no-interpolate", "--format", "json"]
    ran = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    if ran.returncode:
        sys.exit(f"Docker Compose (2.40 or newer) can't read the compose files:\n{ran.stderr.strip()}")
    config = json.loads(ran.stdout)
    for name, service in config["services"].items():  # Compose checks this only when it fills in the variables
        for network in service.get("networks", {}).keys() - config["networks"].keys():
            sys.exit(f"{name} is on the network {network}, which no compose file declares under networks:")
    return config


def folder(source):
    """A mount's source as the page names it: '${LIBRARY_DIR}/downloads' is LIBRARY_DIR/downloads, whatever its
    default. Compose takes an unfilled variable for a relative path and puts the stack's folder before it."""
    variable = re.search(r"\$\{(\w+)(?:[^{}]|\{[^{}]*\})*\}(.*)", source)
    return variable[1] + variable[2] if variable else source.removeprefix(f"{ROOT}/")


def port(entry):
    """(port, where it answers). Compose leaves an entry with a variable as text and takes the others apart."""
    if isinstance(entry, str):
        address = re.fullmatch(r"\$\{(\w+):-([\d.]+)\}:(\d+):\d+(?:/(\w+))?", entry)
        if not address:
            return entry, "As `.env` says"
        name, default, published, protocol = address.groups()
        return f"{published}/{protocol or 'tcp'}", f"{where(default)}, or the address in `{name}`"
    return f"{entry['published']}/{entry['protocol']}", where(entry.get("host_ip", ""))


def where(ip):
    return "The server alone" if ip.startswith("127.") else f"`{ip}`" if ip and ip != "0.0.0.0" else "Every address the server has"


def containers(config, modules, module_of):
    found = []
    for name, service in config["services"].items():
        module = module_of(service, modules)
        profiles = service.get("profiles", [])
        mode = service.get("network_mode", "")
        mounts = [(folder(v["source"]), v.get("read_only", False)) for v in service.get("volumes", [])
                  if v.get("source") and not v["source"].startswith("/dev/")]
        environment = service.get("environment", {})
        build = service.get("build", {}).get("context", "").removeprefix(f"{ROOT}/")
        found.append(Container(
            name=service.get("container_name", name),
            module=module,
            extras=() if module in profiles else tuple(profiles),
            image=f"built from `{build}`" if build else f"`{re.split(r'@|:(?!.*/)', service['image'])[0]}`",
            networks=(HOST,) if mode == HOST else tuple(sorted(service.get("networks", {}))),
            borrows=mode.removeprefix("service:") if mode.startswith("service:") else "",
            ports=tuple(port(p) for p in service.get("ports", [])),
            address=service.get("labels", {}).get("tsdproxy.name") or (environment["TS_HOSTNAME"] if "TS_SERVE_CONFIG" in environment else ""),
            writes=tuple(sorted(path for path, read_only in mounts if not read_only)),
            reads=tuple(sorted(path for path, read_only in mounts if read_only))))
    return found


# ---------- drawing ----------

def code(names):
    return ", ".join(f"`{n}`" for n in names)


def table(heads, rows):
    return ["| " + " | ".join(heads) + " |", "|" + "---|" * len(heads), *("| " + " | ".join(r) + " |" for r in rows), ""]


class Diagram:
    """A Mermaid flowchart. A box's kind is its shape."""
    SHAPES = {"container": '["{}"]', "network": '(["{}"])', "folder": '[("{}")]', "outside": '{{{{"{}"}}}}'}

    def __init__(self):
        self.ids, self.lines = {}, []

    def box(self, kind, label):
        if (kind, label) not in self.ids:
            self.ids[kind, label] = f"n{len(self.ids)}"
            self.lines.append(f"  {self.ids[kind, label]}{self.SHAPES[kind].format(label)}")
        return self.ids[kind, label]

    def link(self, start, arrow, end):
        self.lines.append(f"  {start} {arrow} {end}")

    def text(self):
        return ["```mermaid", "flowchart LR", *self.lines, "```", ""]


def alike(items, key):
    """Containers that would have the same lines, as one box: [(the names, one per line; the key), ...]."""
    groups = defaultdict(list)
    for item in items:
        groups[key(item)].append(item.name)
    return [("<br/>".join(sorted(names)), k) for k, names in sorted(groups.items(), key=lambda g: sorted(g[1]))]


def modules_section(modules, found):
    rows = []
    for name, m in modules.items():
        own = [c for c in found if c.module == name]
        rows.append([f"[`{name}`](#{name})" if own else f"`{name}`", m["title"], f"{m['tagline']}.",
                     code(m.get("requires", [])), str(len(own))])
    return ["## Modules", "",
            f"The server is made of {len(modules)} modules, {len(found)} containers in all. A module runs when it is chosen, "
            "with the ones it needs. `core` always runs.", "",
            *table(["Module", "Name", "What it does", "Needs", "Containers"], rows)]


def needs_section(modules):
    parts = {p["id"]: p for m in modules.values() for p in m.get("parts", [])}
    providers = {p["id"]: p for m in modules.values() for p in m.get("providers", [])}
    everyone = "network"
    links = [(p["id"], need) for p in parts.values() for need in p.get("needs", []) if need != everyone]
    linked = {i for link in links for i in link}
    diagram = Diagram()

    def box(i):
        if i in providers:
            return diagram.box("outside", providers[i]["name"])
        names = [c.rpartition("/")[2] for c in parts[i].get("containers", [])] or [parts[i].get("mount", "").strip("${}")]
        return diagram.box("container", f"<b>{parts[i]['name']}</b><br/>{'<br/>'.join(names)}")

    for start, end in links:
        diagram.link(box(start), "-->", box(end))
    alone = sorted(p["name"] for i, p in parts.items() if i not in linked)
    return ["## What needs what", "",
            "An arrow goes from a part to what it can't work without. A box is a part of the server, with its containers "
            "under its name. A hexagon is a service outside the server. This is the list that `./homeserver panel` reads "
            "to say where a failure starts ([cli.md](cli.md#the-status-board)).", "",
            *diagram.text(),
            f"Almost every part also needs **{parts[everyone]['name']}** ({code(parts[everyone]['containers'])}), which gives "
            f"each app its address, so the diagram leaves it out. These need nothing else: {', '.join(alone)}.", ""]


def networks_section(config, found):
    members = defaultdict(list)
    for c in found:
        for n in c.networks:
            members[n].append(c)
    bridges = [c for c in found if len(c.networks) > 1]
    crossed = {n for c in bridges for n in c.networks}
    diagram = Diagram()
    label = lambda n: f"<b>{n}</b><br/>{len(members[n])} container{'s' * (len(members[n]) != 1)}"
    for names, networks in alike([c for c in bridges if len(c.networks) <= CROWD], lambda c: c.networks):
        for n in networks:
            diagram.link(diagram.box("container", names), "---", diagram.box("network", label(n)))
    rows = []
    for n in sorted(members, key=lambda n: (n == HOST, -len(members[n]), n)):
        by_module = defaultdict(list)
        for c in members[n]:
            by_module[c.module].append(c.name)
        out = "The server's own" if n == HOST else "No" if config["networks"][n].get("internal") else "Yes"
        rows.append([f"`{n}`", out, "<br/>".join(f"{m}: {code(sorted(names))}" for m, names in sorted(by_module.items()))])
    apart = sorted(set(members) - crossed - {HOST})
    borrowed = [f"`{c.name}` has no network of its own: it uses `{c.borrows}`'s." for c in found if c.borrows]
    return ["## Networks", "",
            "Containers reach each other by name when they share a network. The diagram shows the containers that are on more "
            "than one network, and so join them.", "",
            *diagram.text(),
            *(line for c in bridges if len(c.networks) > CROWD
              for line in (f"`{c.name}` is on {len(c.networks)} networks, so the diagram leaves it out: {code(c.networks)}.", "")),
            *([f"No container joins these to another network: {code(apart)}.", ""] if apart else []),
            f"A container on `{HOST}` has no network of its own. It uses the server's, so it can reach every container and "
            "every port that answers on the server alone.", *(["", *borrowed] if borrowed else []), "",
            *table(["Network", "Reaches the internet", "Containers on it, by module"], rows)]


def ports_section(found):
    rows = [[f"`{number}`", f"`{c.name}`", c.module, at] for c in found for number, at in c.ports]
    return ["## Ports open on the server", "",
            "No other container publishes a port on the server. A container on the "
            f"[`{HOST}` network](#networks) opens its ports itself, and the compose files don't list them.", "",
            *table(["Port", "Container", "Module", "Where it answers"], sorted(rows, key=lambda r: int(re.search(r"\d+", r[0])[0])))]


def shared_folders(found):
    """{folder: (writers, readers)} for the data folders that more than one container mounts. A folder inside
    one that another container mounts counts as that one, except inside a whole tree such as APPDATA_DIR,
    which only the backups mount."""
    data = lambda path: re.match(r"[A-Z_]+(/|$)", path)
    mounted = {path for c in found for path in c.writes + c.reads if data(path)}

    def outermost(path):
        inside = [p for p in mounted if path.startswith(p + "/") and p != "APPDATA_DIR"]
        return min(inside, key=len, default=path)

    users = defaultdict(lambda: (set(), set()))
    for c in found:
        for path in filter(data, c.writes):
            users[outermost(path)][0].add(c.name)
        for path in filter(data, c.reads):
            users[outermost(path)][1].add(c.name)
    return {path: (writers, readers - writers) for path, (writers, readers) in sorted(users.items()) if len(writers | readers) > 1}


def merged(shared):
    """The folders that the same containers write and read, as one box."""
    same = defaultdict(list)
    for path, users in shared.items():
        same[tuple(map(frozenset, users))].append(path)
    return {"<br/>".join(paths): users for users, paths in same.items()}


def groups_of(shared):
    """The shared folders split into sets that have no container in common."""
    groups = []
    for path, (writers, readers) in shared.items():
        touching = [g for g in groups if g[1] & (writers | readers)]
        groups = [g for g in groups if g not in touching]
        groups.append(({path}.union(*(g[0] for g in touching)), (writers | readers).union(*(g[1] for g in touching))))
    return sorted((paths for paths, _ in groups), key=lambda paths: (-len(paths), sorted(paths)))


def folders_section(found):
    shared = shared_folders(found)
    whole = [c.name for c in found if "APPDATA_DIR" in c.reads]
    lines = ["## Folders that containers share", "",
             "This is how files get from one app to another. An arrow into a folder means that the container writes there, and "
             "an arrow out of it means that the container only reads it. `APPDATA_DIR` and the other names in capitals are "
             "settings in `.env`. The folders that one container alone uses are under its module, [below](#containers-by-module).", ""]
    if whole:
        lines += [f"The diagrams leave out {code(whole)}, which also reads the whole of `APPDATA_DIR`.", ""]
    drawn = merged(shared_folders([c for c in found if c.name not in whole]))
    for paths in groups_of(drawn):
        if len(paths) < 2:
            continue
        diagram = Diagram()
        uses = lambda c: tuple(tuple(p for p in sorted(paths) if c.name in drawn[p][way]) for way in (0, 1))
        for label, (writes, reads) in alike([c for c in found if any(uses(c))], uses):
            for path in reads:
                diagram.link(diagram.box("folder", path), "-->", diagram.box("container", label))
            for path in writes:
                diagram.link(diagram.box("container", label), "-->", diagram.box("folder", path))
        lines += diagram.text()
    rows = [[f"`{path}`", code(sorted(writers)), code(sorted(readers))] for path, (writers, readers) in shared.items()]
    return [*lines, *table(["Folder", "Written by", "Only read by"], rows)]


def module_sections(modules, found):
    lines = ["## Containers by module", "",
             "**Writes** and **Only reads** list what each container mounts: its own data, folders of yours, and files of this "
             "repository. **Address** is the name in `https://<name>.<tailnet>`.", ""]
    for name, m in modules.items():
        rows = [[f"`{c.name}`" + (f"<br/>with the extra {code(c.extras)}" if c.extras else ""), c.image,
                 code([c.address]) if c.address else "", code(c.networks) or f"`{c.borrows}`'s",
                 "<br/>".join(f"`{p}`" for p in c.writes), "<br/>".join(f"`{p}`" for p in c.reads)]
                for c in sorted(found, key=lambda c: c.name) if c.module == name]
        if rows:
            lines += [f"### {name}", "", f"{m['title']}. {m['tagline']}.", "",
                      *table(["Container", "Image", "Address", "Networks", "Writes", "Only reads"], rows)]
    return lines


def page():
    cli = runpy.run_path(str(ROOT / "homeserver"))
    modules = {name: m for name, m in cli["load_modules"](ROOT).items() if not m.get("local")}
    config = compose_config()
    found = containers(config, modules, cli["module_of"])
    return "\n".join([
        "# What runs on the server", "",
        "<!-- Written by scripts/inventory.py from the compose files and each module.toml. Don't edit it. -->", "",
        "This page lists every module, container, network, open port and shared folder. `scripts/inventory.py` writes it from "
        "`stacks/*/compose.yaml` and `stacks/*/module.toml`, and a test fails when it is out of date. "
        "[architecture.md](architecture.md) explains how the parts work together, and why.", "",
        *modules_section(modules, found), *needs_section(modules), *networks_section(config, found),
        *ports_section(found), *folders_section(found), *module_sections(modules, found)]).rstrip() + "\n"


def main():
    parser = argparse.ArgumentParser(description="Write docs/inventory.md from the compose files and the module manifests.")
    parser.add_argument("--check", action="store_true", help="change nothing: exit 1 when the page is out of date")
    args = parser.parse_args()
    new, old = page(), PAGE.read_text() if PAGE.exists() else ""
    if not args.check:
        PAGE.write_text(new)
    elif new != old:
        changes = "\n".join(list(difflib.unified_diff(old.splitlines(), new.splitlines(), "docs/inventory.md", "the compose files", n=0, lineterm=""))[:40])
        sys.exit(f"{changes}\n\ndocs/inventory.md is out of date. Run scripts/inventory.py and commit the page it writes.")


if __name__ == "__main__":
    main()
