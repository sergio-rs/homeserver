"""./homeserver panel: the server's status on a full screen, drawn again by itself.

It shows the host's numbers, each group's parts with their state, and what depends on what, so a
part that is held back by something it needs says which. The data is cli/status.py's board; how it
looks (marks, colours, line characters) is the three tables below and nothing else.
"""
import fcntl
import http.client
import json
import math
import os
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import termios
import textwrap
import threading
import time
import tty
from datetime import datetime, timezone
from pathlib import Path

import status
import ui

# The look, each as (a terminal with Unicode, the Linux console's font, plain ASCII).
MARKS = {"ok": ("●", "●", "+"), "warn": ("▲", "▲", "!"), "down": ("✖", "✗", "x"), "waits": ("▼", "▼", "v"),
         "off": ("○", "·", "-"), "unknown": ("?", "?", "?"), "missing": ("✖", "✗", "x")}
# Colours by what they say, in cli/ui.py's names. Only what is wrong takes a colour of its own: a group that
# is well has the lit dot of what is well and its parts a quiet one ("part"), and a part that something else holds
# back is dimmed ("waits", and "held" for its name), so that what is down itself is what stands out.
COLORS = {"ok": "success", "warn": "warning", "down": "destructive", "waits": "muted-foreground", "off": "border", "unknown": "border",
          "missing": "destructive", "frame": "border", "title": "bold", "quiet": "muted-foreground", "part": "border", "held": "muted-foreground"}
LINES = {"h": ("─", "─", "-"), "v": ("│", "│", "|"), "tl": ("╭", "╭", "+"), "tr": ("╮", "╮", "+"),
         "bl": ("╰", "╰", "+"), "br": ("╯", "╯", "+"), "needs": ("→", "→", ">"), "and": ("·", "·", "|"),
         "full": ("━", "━", "#"), "empty": ("─", "─", "."), "more": ("…", "…", "..")}
SHOWN = ("down", "waits", "warn", "ok", "off", "unknown")  # worst first
HUB = 4            # needed by more parts than this: drawn as "N apps", not one by one
BOXED = (100, 30)  # columns and rows from which each group gets a box
BACKUP_OLD = 2 * 86400


class Look:
    """A Style and which of the three sets of characters the screen can draw."""

    def __init__(self, style, env=None):
        env = os.environ if env is None else env
        utf8 = style.unicode or ui.detect({**env, "TERM": "xterm"}, False).unicode
        self.s, self.tier = style, 0 if style.unicode else 1 if env.get("TERM") == "linux" and utf8 else 2

    def g(self, name):
        return LINES[name][self.tier]

    def paint(self, text, *names):
        return self.s.paint(text, *(COLORS.get(n, n) for n in names))

    def mark(self, state, color=None):
        return self.paint(MARKS[state][self.tier], color or state)


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def collect(modules, env, root, deploy_state, now, docker=None):
    """The status as one document: the board's lights from Docker, the providers (not asked yet: each
    keeps its "check" address), the host's numbers, the version and when it was last updated."""
    listed = status.board(modules, env, root)
    described = subprocess.run(["git", "describe", "--tags", "--always"], cwd=root, capture_output=True, text=True)
    doc = {"v": 1, "updated": iso(now), "version": described.stdout.strip(),
           "deployed": int(deploy_state.stat().st_mtime) if deploy_state.exists() else None}
    try:
        containers = {c["Names"][0].lstrip("/"): c for c in (docker or status.docker_get())("/containers/json?all=1")}
    except (OSError, ValueError, KeyError, TypeError, IndexError, http.client.HTTPException):
        doc["problem"] = "Docker isn't answering"
    else:
        doc["services"] = status.lights(listed, containers, set(env.get("COMPOSE_PROFILES", "").split(",")))
    doc["providers"] = [{**p, "state": "unknown"} for p in listed["providers"]]
    doc["host"] = status.host(status.read_host(env))
    doc["backup"] = {"last": status.last_backup(env)}
    return doc


def is_socket(address):
    return stat.S_ISSOCK(os.stat(address).st_mode)


def document(doc):
    """doc, when it has the shape collect gives; a ValueError naming the first thing that hasn't.
    A feed is another program's word, and the drawing takes this shape as given."""
    def need(right, what):
        if not right:
            raise ValueError(f"what it gives is no status document: {what}")

    text = lambda v: isinstance(v, str)
    number = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    table = lambda v: isinstance(v, dict)
    rows = lambda v: isinstance(v, list) and all(map(table, v))
    words = lambda v: isinstance(v, list) and all(map(text, v))
    or_none = lambda test: lambda v: v is None or test(v)

    def keys(entry, what, must, may):
        """Each key of must is there, and each of may that is there too, with a value its test takes."""
        for key, test in (must | may).items():
            if key in must or key in entry:
                need(key in entry, f"{what} has no {key}")
                need(test(entry[key]), f"the {key} of {what} is {entry[key]!r}"[:120])

    need(table(doc), "it is no object")
    keys(doc, "the document", {}, {"services": rows, "providers": rows, "host": table, "backup": or_none(table),
                                   "problem": or_none(text), "version": or_none(text), "deployed": or_none(number)})
    for group in doc.get("services", []):
        keys(group, "a group", {"name": text, "parts": rows}, {})
        for part in group["parts"]:
            keys(part, f"a part of {group['name']}", {"id": text, "name": text, "state": status.ORDER.__contains__},
                 {"needs": words, "note": or_none(text)})
    for provider in doc.get("providers", []):
        keys(provider, "a provider", {"id": text, "name": text},
             {"state": ("ok", "down", "unknown").__contains__, "check": or_none(text)})
    host = doc.get("host", {})
    part_of = lambda whole: lambda v: number(v) and 0 <= v <= whole
    keys(host, "the host", {}, {"cpu_pct": part_of(100), "temp_c": number, "uptime_s": number, "memory": table, "disks": rows})
    memory = host.get("memory", {})
    keys(memory, "the memory", {}, {"total": or_none(lambda v: number(v) and v >= 0)})
    if memory.get("total"):
        keys(memory, "the memory", {"available": part_of(memory["total"])}, {})
    for disk in host.get("disks", []):
        keys(disk, "a disk", {"name": text, "state": text}, {})
        if disk["state"] == "ok":
            keys(disk, f"the disk {disk['name']}", {"total": lambda v: number(v) and v > 0}, {})
            keys(disk, f"the disk {disk['name']}", {"free": part_of(disk["total"])}, {})
    keys(doc.get("backup") or {}, "the backup", {}, {"last": or_none(number)})
    return doc


def read_feed(address):
    """The document another ./homeserver --json panel --offline wrote: a file, or a Unix socket that
    answers with it. When that one failed, what it gives is --json's {"ok": false, "error": why}: the
    why is the problem to show."""
    if is_socket(address):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(20)
            s.connect(address)
            with s.makefile("rb") as answer:
                doc = json.load(answer)
    else:
        doc = json.loads(Path(address).read_text())
    if isinstance(doc, dict) and doc.get("ok") is False:
        return {"problem": str(doc.get("error") or "The status can't be read")}
    return document(doc)


def finish(doc, cache, now, ask=True, cpu=None):
    """The document ready to show: the providers' states (asked now with ask, else what cache holds),
    who waits on what, and the CPU in use since the last look (cpu: an earlier status.cpu_counters)."""
    providers = doc.get("providers", [])
    if ask:
        doc["providers"] = status.check_providers(providers, cache, now)
    else:
        doc["providers"] = [{**p, "state": cache.get(p["id"], [p.get("state", "unknown")])[0]} for p in providers]
    status.explain(doc.get("services", []), doc["providers"])
    if cpu:
        try:
            doc.setdefault("host", {})["cpu_pct"] = status.host({"stat": Path("/proc/stat").read_text()}, cpu)["cpu_pct"]
        except OSError:
            pass
    return doc


def counters():
    try:
        return status.cpu_counters(Path("/proc/stat").read_text())
    except OSError:
        return None


# ---------- drawing ----------

def ago(seconds):
    for unit, span in (("d", 86400), ("h", 3600), ("min", 60)):
        if seconds >= span:
            return f"{int(seconds // span)} {unit} ago"
    return "just now"


def size(n):
    return f"{n / 2**30:.0f} GB" if n >= 10 * 2**30 else f"{n / 2**30:.1f} GB"


def shown(part):
    """The state a part is drawn in: one that runs but needs something that is down, waits."""
    return "waits" if part.get("waits") and part["state"] in ("ok", "warn") else part["state"]


def worst(states):
    return min(states, key=SHOWN.index, default="unknown")


def pad(text, width):
    return text + " " * max(0, width - ui.cols(text))


def gauge(look, used, width):
    filled = min(width, round(width * used))
    return look.paint(look.g("full") * filled, "down" if used > 0.9 else "warn" if used > 0.75 else "ok") + look.paint(look.g("empty") * (width - filled), "frame")


def numbers(doc, look, now, room, roomy):
    """The host's numbers: the gauges in columns that read downwards, as at most two lines no wider than
    room with the bars as long as that leaves, and the facts that go into the bottom edge of their box."""
    host = doc.get("host", {})
    cells = []  # the name, how much of it is in use (None: it is missing), what follows the figure
    if "cpu_pct" in host:
        cells.append(("CPU", host["cpu_pct"] / 100, f"{host['temp_c']}{'°C' if look.tier < 2 else ' C'}" if "temp_c" in host else ""))
    if host.get("memory", {}).get("total"):
        m = host["memory"]
        cells.append(("Memory", 1 - m["available"] / m["total"], f"{size(m['available'])} free" if roomy else ""))
    for disk in host.get("disks", []):
        there = disk["state"] == "ok"
        cells.append((disk["name"], 1 - disk["free"] / disk["total"] if there else None, f"{size(disk['free'])} free" if there and roomy else ""))
    lines = []
    while cells and not lines:
        for tall in (1, 2):
            columns = [cells[i:i + tall] for i in range(0, len(cells), tall)]
            names = [max(len(name) for name, _, _ in column) for column in columns]
            after = [max(len(extra) for _, _, extra in column) for column in columns]
            fixed = sum(n + 6 + (e + 2 if e else 0) for n, e in zip(names, after)) + 3 * (len(columns) - 1)
            bar = min(24, (room - fixed) // len(columns))
            if bar >= 6:
                def cell(name, used, extra, n, e):
                    figure = (pad(f"{look.mark('missing')} {look.paint('missing', 'missing')}", bar + 5) if used is None
                              else f"{gauge(look, used, bar)} {round(100 * used):>3}%")
                    return f"{pad(name, n)} {figure}" + (f"  {look.paint(pad(extra, e), 'quiet')}" if e else "")
                lines = ["   ".join(cell(*column[row], n, e) for column, n, e in zip(columns, names, after) if row < len(column))
                         for row in range(tall)]
                break
        else:
            cells.pop()
    facts = []
    last = (doc.get("backup") or {}).get("last")
    if last:
        facts.append(look.paint(f"last backup {ago(now - last)}", "warn" if now - last > BACKUP_OLD else "quiet"))
    if "uptime_s" in host:
        facts.append(look.paint(f"up {ago(host['uptime_s']).removesuffix(' ago')}" if host["uptime_s"] >= 60 else "just started", "quiet"))
    return lines, facts


def part_line(part, names, look, room):
    """A part's row: its mark and name, then why it isn't well, in as many words as fit in room."""
    state = shown(part)
    if part.get("waits"):
        cause = names.get(part["waits"][0], part["waits"][0]) + (f" +{len(part['waits']) - 1}" if len(part["waits"]) > 1 else "")
        whys = [f"needs {cause}", f"{look.g('needs')} {cause}"]
    else:
        whys = [{"down": part.get("note") or "down", "warn": part.get("note") or "check it", "off": "off"}.get(state, "")]
    row = f"{look.mark(state, 'part' if state == 'ok' else None)} {look.paint(part['name'], {'off': 'quiet', 'waits': 'held'}.get(state))}"
    gap, why = next(((gap, w) for w in whys for gap in ("  ", " ") if w and ui.cols(row + gap + w) <= room), ("", ""))
    return ui.fit(row + gap + look.paint(why, state if why else None), room, look.s)


def edge(look, corners, width, left=(), right=(), state="frame"):
    """A box's top or bottom edge, width columns: left's pieces set into it from its start and right's from
    its end. What has no room goes: left's last pieces, then right's, and then the one left is cut."""
    line = lambda text: look.paint(text, state)
    left, right, h = list(left), list(right), look.g("h")
    set_in = lambda pieces: line(h * 2).join(f" {piece} " for piece in pieces)
    while (rest := width - 4 - ui.cols(set_in(left)) - ui.cols(set_in(right))) < bool(left and right):
        if len(left) > 1:
            left.pop()
        elif right:
            right.pop()
        else:
            left = [ui.fit(left[0], width - 6, look.s)]
            break
    rest = width - 4 - ui.cols(set_in(left)) - ui.cols(set_in(right))
    return line(look.g(corners[0]) + h) + set_in(left) + line(h * rest) + set_in(right) + line(h + look.g(corners[1]))


def box(look, width, lines, left=(), right=(), foot=(), state="frame"):
    """lines in a frame width columns wide: left and right set into its top edge, foot into its bottom one."""
    side = look.paint(look.g("v"), state)
    body = [f"{side} {pad(ui.fit(line, width - 4, look.s), width - 4)} {side}" for line in lines]
    return [edge(look, ("tl", "tr"), width, left, right, state), *body, edge(look, ("bl", "br"), width, (), foot, state)]


def rule(look, title, width):
    return look.paint(look.g("h") * 2, "frame") + f" {look.paint(title, 'title')} " + look.paint(
        look.g("h") * max(0, width - 4 - ui.cols(title)), "frame")


def arrange(heights, n):
    """Which blocks go in which of up to n columns, in order, none taller than it has to be."""
    cap = max(max(heights), -(-sum(heights) // n))
    columns, tall = [[]], 0
    for i, h in enumerate(heights):
        if columns[-1] and tall + h > cap and len(columns) < n:
            columns.append([])
            tall = 0
        columns[-1].append(i)
        tall += h
    return columns


def dependency_lines(doc, look):
    """What holds what back, worst first: a line for each thing that is down and what it stops, then
    the chains from the apps to what they need outside, then the other needs. Each line is a list
    of pieces joined by the arrow, so a line too long loses its first pieces."""
    parts = [p for g in doc.get("services", []) for p in g["parts"] if p["state"] != "off"]
    providers = doc.get("providers", [])
    names = {p["id"]: p["name"] for p in [*parts, *providers]}
    state = {p["id"]: shown(p) for p in parts} | {p["id"]: p["state"] for p in providers}
    needs = {p["id"]: [n for n in p.get("needs", []) if n in names] for p in parts}
    users = {}
    for p in parts:
        for n in needs[p["id"]]:
            users.setdefault(n, []).append(p["id"])

    def piece(ids):
        return look.paint(f" {look.g('and')} ", "frame").join(
            names[i] if state[i] == "ok" else f"{look.mark(state[i])} {look.paint(names[i], state[i])}" for i in ids)

    lines = []
    causes = list(dict.fromkeys([w for p in parts for w in p.get("waits", [])]
                                + [p["id"] for p in parts if p["state"] == "down" and not p.get("waits")]))
    for cause in causes:
        held = [p["name"] for p in parts if cause in p.get("waits", [])]
        line = f"{look.mark('down')} {look.paint(names.get(cause, cause) + ' is down', 'down', 'title')}"
        lines.append([line + (f"  {look.paint(look.g('needs'), 'frame')} holds back {', '.join(held)}" if held else "")])

    tall = {}

    def height(i, path=()):
        if i not in tall:
            tall[i] = 1 + max((height(u, (*path, i)) for u in users.get(i, []) if u not in path), default=0)
        return tall[i]

    drawn, covered = set(), set()

    def chain(bottom):
        """The pieces above bottom (ids): the longest way up, to an app nothing needs or one drawn before."""
        path, below, above = [], bottom, list(dict.fromkeys(u for b in bottom for u in users.get(b, [])))
        while above:
            if len(above) > HUB:
                path.insert(0, f"{len(above)} apps")
                covered.update((u, b) for u in above for b in below)
                break
            best = max(above, key=height)
            covered.update((best, b) for b in below if b in needs[best])
            path.insert(0, piece([best]))
            if best in drawn:
                break
            drawn.add(best)
            below, above = [best], users.get(best, [])
        return path

    ends = {}
    for i in names:
        if not needs.get(i) and users.get(i):
            ends.setdefault(tuple(users[i]), []).append(i)
    for bottom in ends.values():
        drawn.update(bottom)
        lines.append([*chain(bottom), piece(bottom)])
    rest = {}
    for target in names:
        left = tuple(u for u in users.get(target, []) if (u, target) not in covered)
        if left:
            rest.setdefault(left, []).append(target)
    lines += [[piece(above), piece(targets)] for above, targets in rest.items()]
    return lines


def fit_chain(pieces, room, look):
    arrow = f" {look.paint(look.g('needs'), 'frame')} "
    while len(pieces) > 2 and ui.cols(arrow.join(pieces)) > room:
        pieces = [look.g("more"), *pieces[2 if pieces[0] == look.g("more") else 1:]]
    return ui.fit(arrow.join(pieces), room, look.s)


def frame(doc, look, cols, rows, now, live=False, note=""):
    """The whole screen as at most rows lines, none wider than cols. note: why the data is old."""
    if cols < 40 or rows < 10:
        return [ui.fit("homeserver panel: this window is too small for it", cols, look.s)]
    boxed = cols >= BOXED[0] and rows >= BOXED[1]
    groups = doc.get("services", [])
    parts = [p for g in groups for p in g["parts"] if p["state"] != "off"]
    names = {p["id"]: p["name"] for p in [*parts, *doc.get("providers", [])]}
    bad = sum(shown(p) != "ok" for p in parts) + sum(p["state"] == "down" for p in doc.get("providers", []))
    if note or doc.get("problem"):
        state, verdict = ("warn", note) if note else ("down", doc["problem"])
    elif bad:
        state, verdict = "down" if any(shown(p) == "down" for p in parts) else "warn", f"{bad} of {len(parts)} need a look"
    elif parts:
        state, verdict = "ok", f"All {len(parts)} well"
    else:
        state, verdict = "off", "Nothing is on yet"
    head = [f"{look.mark(state)} {look.paint('homeserver', 'title')}",
            *(look.paint(text, "quiet") for text in (doc.get("version"), f"updated {ago(now - doc['deployed'])}" if doc.get("deployed") else "") if text)]
    told = [look.paint(verdict, state, "title" if bad and not note else None), time.strftime("%H:%M", time.localtime(now))]
    gauges, facts = numbers(doc, look, now, cols - 4, boxed)
    lines = box(look, cols, gauges, head, told, facts)
    if doc.get("problem") and doc["problem"] not in ui.ANSI.sub("", lines[0]):
        # The top edge has no room for it (or says since when the news is old): inside the box then, in full.
        said = [look.paint(line, "down") for line in textwrap.wrap(doc["problem"], cols - 4)]
        lines = box(look, cols, [*said, *gauges], head, told if note else told[1:], facts)
    foot = [look.paint(f"  q quit {look.g('and')} r refresh now", "quiet")] if live else []
    chains = dependency_lines(doc, look)
    edges = 2 if boxed else 1
    spare = rows - len(lines) - len(foot)
    least = min(len(chains), 3) + edges if chains else 0
    most = min(len(chains), 8) + edges if chains else 0

    heights = [len(g["parts"]) + edges for g in groups]
    columns = []
    if groups:
        # As few columns as leave room for the dependencies under them: for eight lines of them, else for three.
        first = max(2, -(-cols // 56))
        choices = [arrange(heights, n) for n in range(first, max(first, cols // 24) + 1)]
        tall = lambda columns: max(sum(heights[i] for i in column) for column in columns)
        columns = next((c for room in (most, least) for c in choices if tall(c) <= spare - room), choices[-1])
    gap = 1 if boxed else 2
    wide = (cols - (0 if boxed else 2) - gap * (len(columns) - 1)) // max(len(columns), 1)
    drawn = []
    for column in columns:
        block = []
        for i in column:
            group = groups[i]
            on = [shown(p) for p in group["parts"] if p["state"] != "off"]
            state = worst([shown(p) for p in group["parts"]])
            title = f"{look.mark(state)} {look.paint(group['name'], 'title')}"
            count = look.paint(f"{on.count('ok')}/{len(on)}", "quiet")
            rows_ = [part_line(p, names, look, wide - (4 if boxed else 2)) for p in group["parts"]]
            if boxed:
                block += box(look, wide, rows_, [title], [count], state=state if state in ("down", "warn") else "frame")
            else:
                title = ui.fit(title, wide - 2 - ui.cols(count), look.s)
                block += [pad(title, wide - 1 - ui.cols(count)) + count, *("  " + r for r in rows_)]
        drawn.append(block)
    body = []
    for row in range(min(max((len(b) for b in drawn), default=0), max(0, spare - least))):
        body.append(("" if boxed else "  ") + (" " * gap).join(pad(b[row] if row < len(b) else "", wide) for b in drawn).rstrip())
    lines += body
    left_rows = rows - len(lines) - len(foot)
    if chains and left_rows > edges:
        shown_chains = [fit_chain(c, cols - 4, look) for c in chains[:left_rows - edges]]
        lines += (box(look, cols, shown_chains, [look.paint("Depends on", "title")]) if boxed
                  else [rule(look, "Depends on", cols), *("  " + c for c in shown_chains)])
    return [*lines, *foot][:rows]


# ---------- the screen ----------

LID = "/proc/acpi/button/lid"
TIOCLINUX, BLANK, UNBLANK = 0x541C, 14, 4


def lid_closed(base=LID):
    """True with the laptop's lid shut, False open, None on a machine without one."""
    try:
        states = [p.read_text() for p in Path(base).glob("*/state")]
    except OSError:
        return None
    return any("closed" in s for s in states) if states else None


def console_blank(base="/sys/module/kernel/parameters/consoleblank"):
    """The minutes after which the Linux console blanks itself, or None where that can't be read."""
    try:
        return -(-int(Path(base).read_text()) // 60)
    except (OSError, ValueError):
        return None


def console_colours():
    """What gives the Linux console the palette's colours: it has sixteen, so its red, green, yellow and
    blue, and the bright ones that bold text takes, become the destructive, the success, the warning and
    the primary. "\x1b]R" gives the console's own back. Each ends as a terminal expects, so one that only
    says it is a console reads on."""
    codes = ""
    for slot, name in ((1, "destructive"), (2, "success"), (3, "warning"), (4, "primary")):
        shade = ui.PALETTE[name][1][1][1:]
        codes += f"\x1b]P{slot:X}{shade}\x1b\\\x1b]P{slot + 8:X}{shade}\x1b\\"
    return codes


def paint_frame(out, lines, last, cols):
    """Only the lines that changed, each over the old one: nothing is cleared first, so nothing flickers.
    What an old, longer line leaves is erased after the new one, except after a line as wide as the
    screen: there the cursor still sits on the last character, and erasing from it would take it away."""
    changed = [f"\x1b[{i + 1};1H{lines[i]}\x1b[0m" + ("\x1b[K" if ui.cols(lines[i]) < cols else "") if i < len(lines)
               else f"\x1b[{i + 1};1H\x1b[K"
               for i in range(max(len(lines), len(last))) if i >= len(last) or i >= len(lines) or lines[i] != last[i]]
    if changed:
        out.write("\x1b[?2026h" + "".join(changed) + "\x1b[?2026l")
        out.flush()


def run(source, look, every, blank=0, out=None, clock=time.time, here=True):
    """Draws the panel until q, Esc or Ctrl-C. source() gives the document, asked again after every
    seconds; here: it is about this machine, so the CPU figure is this machine's between two looks.
    On the Linux console, blank (minutes) sets when the screen goes dark without a key press, and the
    panel rests while it is dark or the lid is shut: it asks nothing and draws nothing."""
    out = out or sys.stdout
    keys = sys.stdin.fileno() if sys.stdin.isatty() else None
    console = os.environ.get("TERM") == "linux" and out.isatty()
    old_keys = termios.tcgetattr(keys) if keys is not None else None
    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_w, False)
    old_wake = signal.set_wakeup_fd(wake_w, warn_on_full_buffer=False)
    old_resize = signal.signal(signal.SIGWINCH, lambda *_: None)
    old_term = signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    before = console_blank() if console and blank else None
    cache, checking = {}, None
    doc, note, last, cpu = None, "", [], counters() if here else None
    due, pressed, shut = 0, clock(), False

    def tell(code):
        if console and keys is not None:
            try:
                fcntl.ioctl(keys, TIOCLINUX, bytes([code]))
            except OSError:
                pass

    try:
        if keys is not None:
            tty.setcbreak(keys)
        out.write("\x1b[?1049h\x1b[?25l\x1b[2J" + (f"\x1b[9;{blank}]" if before is not None else "")
                  + (console_colours() if console else ""))
        out.flush()
        if cpu:
            time.sleep(0.2)  # so the first CPU figure is of now, not of the days since the machine started
        while True:
            now = clock()
            closed = bool(console and lid_closed())
            if closed != shut:
                tell(BLANK if closed else UNBLANK)
                shut, pressed, due = closed, now, 0
            resting = shut or (before is not None and now - pressed >= blank * 60)
            if not resting and now >= due:
                try:
                    fresh, note = source(), ""
                except (OSError, ValueError) as error:
                    fresh, note = None, note or f"no news since {time.strftime('%H:%M', time.localtime(now))}"
                    doc = doc or {"problem": f"The status feed doesn't answer ({error})"}
                if fresh is not None:
                    doc = fresh
                    if not (checking and checking.is_alive()):
                        checking = threading.Thread(target=status.check_providers, daemon=True,
                                                    args=(doc.get("providers", []), cache, now))
                        checking.start()
                finish(doc, cache, now, ask=False, cpu=cpu if fresh is not None else None)
                cpu = counters() if here else None
                size_ = shutil.get_terminal_size((80, 24))
                lines = frame(doc, look, size_.columns, size_.lines, now, live=True, note=note)
                paint_frame(out, lines, last, size_.columns)
                last, due = lines, now + every
            # Resting, a key or the lid ends it; the lid has no event to wait for, so it is looked at every 2 s.
            wait = 2 if resting else min(2, max(0.0, due - now)) if console else max(0.0, due - now)
            ready = select.select([fd for fd in (keys, wake_r) if fd is not None], [], [], wait)[0]
            if wake_r in ready:  # the window changed size
                os.read(wake_r, 64)
                out.write("\x1b[2J")
                last, due = [], 0
            if keys in ready:
                key = os.read(keys, 32)
                if key in (b"q", b"Q", b"\x1b", b"\x03", b""):
                    return
                if resting or key in (b"r", b"R"):
                    due = 0
                pressed = clock()
    except KeyboardInterrupt:
        return
    finally:
        out.write((f"\x1b[9;{before}]" if before is not None else "") + ("\x1b]R\x1b\\" if console else "")
                  + "\x1b[0m\x1b[2J\x1b[H\x1b[?25h\x1b[?1049l")
        out.flush()
        if old_keys is not None:
            termios.tcsetattr(keys, termios.TCSADRAIN, old_keys)
        signal.set_wakeup_fd(old_wake)
        signal.signal(signal.SIGWINCH, old_resize)
        signal.signal(signal.SIGTERM, old_term)
        os.close(wake_r)
        os.close(wake_w)


def command(args, ctx, root, deploy_state):
    """./homeserver panel, as its flags say: one JSON document, one frame, or the live screen."""
    if args.feed:
        def source():
            return read_feed(args.feed)
    else:
        def source():
            return collect(ctx["modules"], ctx["env"], root, deploy_state, time.time())
    out = ctx["out"]
    try:
        here = not args.feed or is_socket(args.feed)  # a file may be another machine's: its CPU figure stays
        if out.s.animate and not args.once and not args.json:
            return run(source, Look(out.s), max(1, args.every), args.blank, here=here)
        cpu = counters() if here else None
        if cpu:
            time.sleep(0.2)  # the CPU in use now, not on average since the machine started
        doc = source()
    except (OSError, ValueError) as error:
        raise RuntimeError(f"the status feed at {args.feed} doesn't answer: {error}" if args.feed else str(error)) from error
    finish(doc, {}, time.time(), ask=not args.offline, cpu=cpu)
    if args.json:
        if not args.offline:
            for provider in doc["providers"]:
                provider.pop("check", None)
        return doc
    size_ = shutil.get_terminal_size((80, 24))
    for line in frame(doc, Look(out.s), size_.columns, size_.lines, time.time()):
        out.write(line)
