"""Terminal UI for ./homeserver: what the terminal can do, glyphs, rail lines, spinner steps, multiselect."""
import getpass
import os
import re
import select
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import unicodedata
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, replace

GLYPHS = {  # name: (unicode, ascii)
    "bar": ("│", "|"), "start": ("┌", "+"), "end": ("└", "+"),
    "active": ("◆", "*"), "done": ("◇", "o"), "warn": ("▲", "!"), "cancel": ("■", "x"),
    "ok": ("✔", "+"), "fail": ("✖", "x"), "skip": ("○", "-"), "act": ("⏺", "*"), "run": ("›", ">"),
    # A check's state, in doctor and every summary: the weight of the steps' marks and the panel's, never thin letters.
    "pass": ("✔", "+"), "warning": ("▲", "!"), "error": ("✖", "x"), "info": ("◆", "i"),
    "on": ("●", "*"), "off": ("○", "-"), "checked": ("◼", "[x]"), "unchecked": ("◻", "[ ]"),
    "pointer": ("❯", ">"), "elbow": ("⎿", "L"), "dot": ("·", "-"), "ellipsis": ("…", "..."),
    "tl": ("╭", "+"), "tr": ("╮", "+"), "bl": ("╰", "+"), "br": ("╯", "+"), "h": ("─", "-"),
    "arrows": ("↑/↓", "up/down"), "right": ("→", "right"), "left": ("←", "left"),
    "full": ("█", "#"), "empty": ("░", "."),
}
SPINNER = ("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏", "|/-\\")
ATTRS = {"bold": "1", "muted-foreground": "2"}  # the terminal's own bold and dim: they follow its theme, light or dark
# Every colour ./homeserver prints, in the brand's tokens (docs/brand.md). The foreground and the background
# are the terminal's own and the CLI never sets them. name: (the code with 16 colours, where the terminal's
# theme picks the shade, (256 colours, truecolor) on a dark background, (256 colours, truecolor) on a light one).
PALETTE = {
    "primary":     ("94", (110, "#74a7e8"), (25, "#2e64a6")),   # oklch(72% .11 255), oklch(50% .12 255): the open question, commands, links, tips, what is picked
    "success":     ("32", (78, "#6dc88f"), (29, "#2a7449")),    # oklch(76% .12 155), oklch(50% .1 155): done, ready, well
    "warning":     ("33", (179, "#e8be62"), (94, "#976712")),   # oklch(82% .12 85), oklch(55% .11 75): worth a look
    "destructive": ("31", (203, "#ff6467"), (160, "#e7000b")),  # oklch(70.4% .191 22.216), oklch(57.7% .245 27.325): failed, down
    "border":      ("90", (243, "#737373"), (243, "#737373")),  # oklch(55.6% 0 0): frames, rails, what is off; a terminal has no hairline, so it is the grey that reads on both
}
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\]8;;[^\x1b]*\x1b\\")  # colours and moves, and a link's two ends


@dataclass(frozen=True)
class Style:
    color: bool = False
    unicode: bool = False
    animate: bool = False
    interactive: bool = False
    depth: int = 0  # which of a colour's codes the terminal takes: 0 is 16 colours, 1 is 256, 2 is truecolor
    light: bool = False  # a light background: the palette's darker shades

    def g(self, name):
        return GLYPHS[name][0 if self.unicode else 1]

    def paint(self, text, *names):
        names = [n for n in names if n]
        if not self.color or not names:
            return text
        return f"\x1b[{';'.join(ATTRS.get(n) or self.code(n) for n in names)}m{text}\x1b[0m"

    def code(self, name):
        """The palette's colour in what the terminal takes."""
        basic, *shades = PALETTE[name]
        index, shade = shades[self.light]
        return (basic, f"38;5;{index}", "38;2;" + ";".join(str(n) for n in bytes.fromhex(shade[1:])))[self.depth]

    def link(self, url):
        """url as a link to click where the terminal takes one (OSC 8). The address itself is always what shows."""
        return f"\x1b]8;;{url}\x1b\\{url}\x1b]8;;\x1b\\" if self.color and self.animate and self.unicode else url


def detect(env, tty, stdin_tty=False, no_color=False, plain=False, ask=True, light=None):
    """The Style for one stream. plain is --json: no color, no animation, no prompts. light is what the
    terminal said of its background, where it was asked (ask_background)."""
    term = env.get("TERM", "")
    dumb = term == "dumb"
    if plain or no_color or env.get("NO_COLOR"):
        color = False
    elif env.get("FORCE_COLOR"):
        color = True
    else:
        color = tty and not dumb
    ctype = env.get("LC_CTYPE", "")
    # Python turns a C locale into LC_CTYPE=C.UTF-8 at startup (PEP 538): LANG still says what the user had.
    if ctype.startswith("C.") and env.get("LANG", "C") in ("C", "POSIX", ""):
        ctype = "C"
    locale = env.get("LC_ALL") or ctype or env.get("LANG") or ""
    unicode = not plain and term != "linux" and bool(re.search(r"utf-?8", locale, re.I))
    animate = tty and not dumb and not plain
    interactive = tty and stdin_tty and ask and not plain and "CI" not in env
    depth = 2 if env.get("COLORTERM") in ("truecolor", "24bit") else 1 if "256" in term else 0
    # COLORFGBG is "foreground;background" in the 16 colours, where the terminal sets it: 7 and 15 are the white ones.
    fgbg = env.get("COLORFGBG")
    light = fgbg.rpartition(";")[2] in ("7", "15") if fgbg else bool(light)
    return Style(color, unicode, animate, interactive, depth, light)


def should_ask_background(env, ttys, no_color=False, plain=False):
    """Whether to ask the terminal its background: only where the answer changes the colours. ttys: whether
    stdin, stdout and stderr are terminals."""
    style = detect(env, True, no_color=no_color, plain=plain)
    # All three: with `| less` the pager reads the same terminal and could take the answer for keys.
    # With 16 colours the terminal's theme shades them, so the answer would change nothing.
    return (all(ttys) and style.color and style.depth > 0 and env.get("TERM") != "dumb"
            and not env.get("COLORFGBG") and "CI" not in env)


def parse_background(reply):
    """The terminal's answer to OSC 11 as True (a light background), False (dark), or None (no colour in it)."""
    found = re.search(rb"\x1b\]11;rgba?:([0-9a-f]{1,4})/([0-9a-f]{1,4})/([0-9a-f]{1,4})", reply, re.I)
    if not found:
        return None
    r, g, b = (int(part, 16) / (16 ** len(part) - 1) for part in found.groups())
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.5


def ask_background(timeout=1.0):
    """Ask the terminal its background colour (OSC 11): True for light, False for dark, None when it doesn't say."""
    import termios
    import tty

    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return None
    reply = b""
    try:
        # A background job that touches its terminal is stopped (SIGTTOU, SIGTTIN): it would hang there.
        if os.tcgetpgrp(fd) != os.getpgrp():
            return None
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd, termios.TCSANOW)
            # DA1 behind it: every terminal answers that, so its reply ends the wait where OSC 11 gets none.
            os.write(fd, b"\x1b]11;?\x1b\\\x1b[c")
            end = time.monotonic() + timeout
            while not re.search(rb"\x1b\[\?[0-9;]*c", reply):
                left = end - time.monotonic()
                if left <= 0 or not select.select([fd], [], [], left)[0]:
                    break
                reply += os.read(fd, 256)
        finally:
            termios.tcsetattr(fd, termios.TCSANOW, old)
    finally:
        os.close(fd)
    return parse_background(reply)


def width():
    return shutil.get_terminal_size((80, 24)).columns


def window(s, rows, cursor, fixed):
    """rows cut to what the screen has left beside the fixed lines, around the cursor, with how many are
    out of sight above and below. A list taller than the screen scrolled its question and its cursor away."""
    room = shutil.get_terminal_size((80, 24)).lines - 1 - sum(max(1, -(-cols(line) // width())) for line in fixed) - 2
    if len(rows) <= room + 2:
        return rows
    room = max(3, room)
    top = min(max(0, cursor - room // 2), len(rows) - room)
    more = lambda n, where: f"{s.paint(s.g('bar'), 'primary')}    " + s.paint(f"{n} more {where}" if n else "", "muted-foreground")
    return [more(top, "above"), *rows[top:top + room], more(len(rows) - top - room, "below")]


def cols(text):
    """Columns text takes on screen: emoji and wide characters take two, escapes none."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in ANSI.sub("", text))


def wrap(text, room):
    """text in lines of at most room columns, cut between words only: a command or an address is never
    split. Counts what shows, so painted text and emoji wrap where they should."""
    lines, line = [], ""
    for word in text.split(" "):
        if line and cols(line) + 1 + cols(word) > max(20, room):
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}" if line or lines == [] and line != word == "" else word
    return lines + [line]


def fit(text, room, style):
    """Cut text to room columns so a line never wraps (redraws count rows)."""
    if cols(text) <= room:
        return text
    dots = style.g("ellipsis")
    while text and cols(text) > room - len(dots):
        text = text[:-1]
    return text + dots


def took(seconds):
    return f"{seconds:.1f}s" if seconds < 60 else f"{int(seconds // 60)}m {int(seconds % 60):02d}s"


class Term:
    """One output stream and its Style. rail is on between intro() and outro()."""

    def __init__(self, style, stream, verbose=False):
        self.s, self.stream, self.verbose, self.rail = style, stream, verbose, False
        self.lock, self.spinning = threading.Lock(), False

    def raw(self, text):
        with self.lock:
            self.stream.write(("\r\x1b[K" if self.spinning else "") + text)
            self.stream.flush()

    def write(self, text=""):
        self.raw(text + "\n")

    def bar(self):
        if self.rail:
            self.write(self.s.paint(self.s.g("bar"), "border"))

    def intro(self, title):
        self.write(f"{self.s.paint(self.s.g('start'), 'border')}  {self.s.paint(title, 'bold')}")
        self.rail = True
        self.bar()

    def outro(self, text):
        self.bar()
        first, *rest = wrap(text, width() - 4) if self.s.animate else [text]
        self.write(f"{self.s.paint(self.s.g('end'), 'border')}  {first}")
        self.rail = False
        for part in rest:
            self.write(self.lead() + part)
        self.write()

    def mark(self, glyph, color, text):
        """A state line: the glyph takes the rail's place in a flow. On a terminal, text longer than the
        screen goes on under itself."""
        first, *rest = wrap(text, width() - 4) if self.s.animate else [text]
        self.write(self.s.paint(self.s.g(glyph), color, "bold") + ("  " if self.rail else " ") + first)
        for part in rest:
            self.write((self.lead() if self.rail else "  ") + part)

    def note(self, text, *colors):
        lead = self.s.paint(self.s.g("bar"), "border") + "  " if self.rail else ""
        self.write(lead + self.s.paint(text, *colors))

    def sub(self, text, glyph="elbow"):
        lead = self.s.paint(self.s.g("bar"), "border") + "  " if self.rail else "  "
        mark = self.s.g(glyph) + " " if glyph else "  "
        self.write(lead + self.s.paint(mark + text, "muted-foreground"))

    def act(self, text):
        self.note(f"{self.s.g('act')} {text}", "muted-foreground")

    # The grid every command's report sits on: the rail (or nothing) in column 0 and a heading in column 3,
    # its icon first. A heading's rows hang one step in: the mark in column 6, where the heading's words
    # start, and its text in column 9. So an icon stands alone in its column, and no mark half as wide sits
    # under it, to one side. A line too long for the screen goes on under its own text.
    def lead(self):
        return self.s.paint(self.s.g("bar"), "border") + "  " if self.rail else "   "

    def gap(self):
        self.write(self.s.paint(self.s.g("bar"), "border") if self.rail else "")

    def lines(self, text, *colors, first="", indent=0):
        """text on the grid, wrapped under itself on a terminal. first, indent columns wide, leads its first line."""
        room = width() - 4 - indent if self.s.animate else 10**6
        for i, part in enumerate(wrap(text, room)):
            self.write(self.lead() + (first if i == 0 else " " * indent) + self.s.paint(part, *colors))

    def row(self, glyph, color, text, fix="", under=True):
        """A mark and its text, and under the text what to do about it. under: the row belongs to the
        heading above it and hangs one step in; a line that stands alone starts where a heading does."""
        at = 3 * under
        self.lines(text, first=" " * at + self.s.paint(self.s.g(glyph), color, "bold") + "  ", indent=at + 3)
        if fix:
            self.lines(fix, "muted-foreground", first=" " * (at + 3) + self.s.paint(self.s.g("elbow") + " ", "muted-foreground"), indent=at + 5)

    def panel(self, name, parts, text, tip):
        """init's first screen: a box around text, with the name and the parts set into its top border and
        the tip into its bottom one where there's room for it. parts go from the right while they don't fit.
        The dot before the name lights up where the terminal animates in colour. Under 40 columns it is
        intro()'s line. Opens the rail, as intro() does."""
        s, g, w = self.s, self.s.g, min(width() - 1, 74)
        if w < 39:
            return self.intro(" ".join([name, *parts]))
        while cols(name) + sum(cols(part) + 4 for part in parts) + 8 > w:
            parts = parts[:-1]
        edge = lambda line: s.paint(line, "border")

        def top(*dot):
            head = f" {s.paint(g('on'), *dot)} {s.paint(name, 'bold')} " + "".join(f"{edge(g('h') * 2)} {s.paint(part, 'muted-foreground')} " for part in parts)
            return edge(g("tl") + g("h")) + head + edge(g("h") * (w - 3 - cols(head)) + g("tr"))

        lit = [("border",), ("muted-foreground", "primary"), ("primary",)] if s.animate and s.color else [("primary",)]
        rows, tip = textwrap.wrap(text, w - 5), f" {tip} " if w >= 60 else ""
        self.write(top(*lit[0]))
        for row in rows:
            self.write(f"{edge(g('bar'))}  {row}{' ' * (w - 4 - cols(row))}{edge(g('bar'))}")
        self.write(edge(g("bl") + g("h") * (w - 3 - cols(tip))) + s.paint(tip, "muted-foreground") + edge(g("h") + g("br")))
        self.write()
        for dot in lit[1:]:
            time.sleep(0.22)
            self.raw(f"\x1b[{len(rows) + 3}A\r{top(*dot)}\x1b[{len(rows) + 3}B\r")
        self.rail = True

    @contextmanager
    def step(self, text):
        """Spinner while the body runs; ends with ✔/✖ and the time, and the output's tail on failure."""
        step, start, stop = Step(self), time.monotonic(), threading.Event()
        spinner = threading.Thread(target=self._spin, args=(text, start, stop), daemon=True)
        if self.s.animate:
            self.raw("\x1b[?25l")
            self.spinning = True
            spinner.start()
        else:
            self.mark("run", None, text)
        try:
            yield step
        except BaseException:
            step.failed = step.failed or "cancelled"
            raise
        finally:
            stop.set()
            if self.s.animate:
                spinner.join()
                self.raw("\x1b[?25h")
                self.spinning = False
                self.raw("\r\x1b[K")
            elapsed = self.s.paint(took(time.monotonic() - start), "muted-foreground")
            if step.failed:
                self.mark("fail", "destructive", f"{text}  {self.s.paint(step.failed, 'destructive')}  {elapsed}")
                if not self.verbose:
                    for i, line in enumerate(step.tail):
                        self.sub(line, glyph=None if i else "elbow")
            else:
                self.mark("ok", "success", f"{text}  {elapsed}")

    def _spin(self, text, start, stop):
        frames, i = SPINNER[0 if self.s.unicode else 1], 0
        while not stop.wait(0.08 if i else 0):
            elapsed = took(time.monotonic() - start)
            label = fit(text, width() - len(elapsed) - 8, self.s)
            line = f"{self.s.paint(frames[i % len(frames)], 'primary')}  {label}  {self.s.paint(elapsed, 'muted-foreground')}"
            with self.lock:
                self.stream.write("\r\x1b[K" + line)
                self.stream.flush()
            i += 1


class Step:
    """The running step: follow() runs a command with its output captured (or streamed with -v)."""

    def __init__(self, term):
        self.term, self.tail, self.failed = term, deque(maxlen=15), ""

    def log(self, line):
        line = line.rstrip()
        self.tail.append(line)
        if self.term.verbose:
            self.term.sub(line, glyph=None)

    def follow(self, cmd, cwd):
        with subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace") as proc:
            for line in proc.stdout:
                self.log(line)
        code = proc.returncode
        if code:
            self.failed = f"exit {code}"
        return code


# ---------- multiselect ----------

@dataclass(frozen=True)
class Pick:
    """The multiselect's state; reduce() is the only thing that changes it."""
    n: int
    cursor: int = 0
    picked: frozenset = frozenset()
    status: str = "active"  # active | done | change | back | cancel
    can_change: bool = False  # → ends a single choice with "change"
    can_back: bool = False  # ← ends it with "back"
    needs: tuple = ()  # needs[i]: the indices option i requires; picked always includes them
    brings: tuple = ()  # brings[i]: the indices ticked along with option i (a module's default extras)
    source: int = -1  # the option the last space was pressed on, and
    along: tuple = ()  # what that ticked or unticked besides it, for the line that says so


def closure(start, edges):
    """start plus everything reachable through edges(i)."""
    found, todo = set(), list(start)
    while todo:
        i = todo.pop()
        if i not in found:
            found.add(i)
            todo.extend(edges(i))
    return found


KEYS = {b"\x1b[A": "up", b"\x1bOA": "up", b"k": "up", b"\x1b[B": "down", b"\x1bOB": "down", b"j": "down",
        b"\x1b[C": "right", b"\x1bOC": "right", b"l": "right", b"\x1b[D": "left", b"\x1bOD": "left", b"h": "left", b" ": "toggle", b"a": "all", b"\r": "enter", b"\n": "enter", b"\x1b": "cancel", b"\x03": "cancel"}


def reduce(state, key):
    if key == "up":
        return replace(state, cursor=(state.cursor - 1) % state.n)
    if key == "down":
        return replace(state, cursor=(state.cursor + 1) % state.n)
    if key == "toggle":
        needs = lambda i: state.needs[i] if i < len(state.needs) else ()
        if state.cursor in state.picked:  # off, with whatever needs it
            needed_by = lambda i: [j for j in range(state.n) if i in needs(j)]
            gone = closure([state.cursor], needed_by) & state.picked
            return replace(state, picked=state.picked - gone, source=state.cursor, along=tuple(sorted(gone - {state.cursor})))
        brings = state.brings[state.cursor] if state.cursor < len(state.brings) else ()
        new = closure([state.cursor, *brings], needs) - state.picked
        return replace(state, picked=state.picked | new, source=state.cursor, along=tuple(sorted(new - {state.cursor})))
    if key == "all":
        everything = frozenset(range(state.n))
        return replace(state, picked=frozenset() if state.picked == everything else everything, along=())
    if key == "right" and state.can_change:
        return replace(state, status="change")
    if key == "left" and state.can_back:
        return replace(state, status="back")
    if key in ("enter", "cancel"):
        return replace(state, status="done" if key == "enter" else "cancel")
    return state


def read_key(fd):
    key = os.read(fd, 1)
    # A lone Esc is cancel; an arrow is Esc plus two more bytes that are already waiting.
    while key[:1] == b"\x1b" and len(key) < 3 and select.select([fd], [], [], 0.03)[0]:
        key += os.read(fd, 1)
    return key


def along(options, state):
    """What the last space ticked or unticked besides its own row, and why, in one line; "" when nothing."""
    if not state.along:
        return ""
    needs = lambda i: state.needs[i] if i < len(state.needs) else ()
    label, names = options[state.source][2], lambda found: ", ".join(options[i][2] for i in found)
    if state.source not in state.picked:
        return f"Also unticked: {names(state.along)} ({'they need' if len(state.along) > 1 else 'it needs'} {label})"
    required = closure([state.source], needs)
    needed, brought = [i for i in state.along if i in required], [i for i in state.along if i not in required]
    return "Also ticked: " + "; ".join(part for part in (
        needed and f"{names(needed)} ({label} needs {'them' if len(needed) > 1 else 'it'})",
        brought and f"{names(brought)} ({'come' if len(brought) > 1 else 'comes'} with {label})") if part)


def render(s, title, options, state, heads=None):
    """Lines for the open multiselect. options: [(name, icon, label, tagline, summary)]; the name is
    never shown. An option that needs another sits under it as a branch, one step in per level. Rows
    without a tagline don't set the tagline column. heads: {index: the heading over that row and the
    ones after it}, each after an empty line."""
    needs = lambda i: state.needs[i] if i < len(state.needs) else ()
    depth = lambda i: 1 + max(depth(j) for j in needs(i)) if needs(i) else 0
    depths = [depth(i) for i in range(len(options))]
    pad = max((len(o[2]) + 2 * depths[i] for i, o in enumerate(options) if o[3]), default=0) + 2
    bar = s.paint(s.g("bar"), "primary")
    head, lines, at = [f"{s.paint(s.g('active'), 'primary')}  {s.paint(title, 'bold')}", bar], [], 0
    for i, (_, icon, name, tagline, _) in enumerate(options):
        if heads and i in heads:
            lines += ([bar] if lines else []) + [f"{bar}  {s.paint(heads[i], 'bold')}"]
        at = len(lines) if i == state.cursor else at
        here, on, depth = i == state.cursor, i in state.picked, depths[i]
        branch = "  " * (depth - 1) + s.paint(s.g("end") + " ", "muted-foreground") if depth else ""
        box = s.paint(s.g("on"), "primary") if on else s.paint(s.g("off"), "muted-foreground")
        pointer = s.paint(s.g("pointer"), "primary") if here else " "
        icon = f"{icon} " if s.unicode and icon else ""
        lead = f"{bar}  {pointer} {branch}{box} {icon}"
        if not tagline:
            lines.append(lead + s.paint(fit(name, width() - cols(lead) - 1, s), "bold" if here else None))
            continue
        row = lead + s.paint(name.ljust(pad - 2 * depth), "bold" if here else None)
        lines.append(row + s.paint(fit(tagline, width() - cols(row) - 1, s), None if here else "muted-foreground"))
    hint = f"space pick {s.g('dot')} a all {s.g('dot')} enter done" + (f" {s.g('dot')} {s.g('left')} back" if state.can_back else "")
    foot = [bar] + [f"{bar}    {s.paint(part, 'muted-foreground')}" for part in wrap(options[state.cursor][4], width() - 6)]
    note = along(options, state)
    foot += [bar] + [f"{bar}    {s.paint(part, 'primary')}" for part in wrap(note, width() - 6)] if note else []
    foot += [bar, f"{bar}    {s.paint(hint, 'muted-foreground')}", s.paint(s.g("end"), "primary")]
    return head + window(s, lines, at, head + foot) + foot


def render_choice(s, title, options, state, change="", help_text="", gap=False):
    """Lines for the open single choice. options: [(name, icon, title, tagline)], or with a fifth item,
    a line shown under the list for the option at the cursor. change: what → does. help_text: what the
    choice is about, between the question and the list."""
    pad = max(len(o[2]) for o in options) + 2
    bar = s.paint(s.g("bar"), "primary")
    top, lines = [f"{s.paint(s.g('active'), 'primary')}  {s.paint(title, 'bold')}", bar], []
    top += [f"{bar}  {s.paint(part, 'muted-foreground')}" for part in wrap(help_text, width() - 4)] + [bar] if help_text else []
    top = ([s.paint(s.g("bar"), "border")] if gap else []) + top  # an empty line of the rail after the answers above
    for i, (_, icon, label, tagline, *_) in enumerate(options):
        here = i == state.cursor
        pointer = s.paint(s.g("pointer"), "primary") if here else " "
        icon = f"{icon} " if s.unicode and icon else ""
        head = f"{bar}  {pointer} {icon}{s.paint(label.ljust(pad), 'bold' if here else None)}"
        lines.append(head + s.paint(fit(tagline, width() - cols(head) - 1, s), None if here else "muted-foreground"))
    hint = f"{s.g('arrows')} move {s.g('dot')} enter choose" + (f" {s.g('dot')} {s.g('right')} {change}" if change else "") \
        + (f" {s.g('dot')} {s.g('left')} back" if state.can_back else "")
    detail = options[state.cursor][4] if len(options[state.cursor]) > 4 else ""
    foot = [bar] + ([f"{bar}    {s.paint(part, 'muted-foreground')}" for part in wrap(detail, width() - 6)] + [bar] if detail else [])
    foot += [f"{bar}    {s.paint(hint, 'muted-foreground')}", s.paint(s.g("end"), "primary")]
    return top + window(s, lines, state.cursor, top + foot) + foot


def interact(term, title, state, draw_lines):
    """The raw-terminal loop shared by the prompts: draw, read a key, reduce, until enter or cancel.
    Leaves nothing drawn; raises KeyboardInterrupt on Esc or Ctrl-C."""
    import termios
    import tty

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    drawn = 0

    def draw(lines):
        # Over the old frame line by line, each cleared to its end, then what's left below: clearing it
        # all first showed an empty frame between key presses. ?2026 has the terminal paint it at once.
        nonlocal drawn
        term.raw("\x1b[?2026h" + (f"\x1b[{drawn}A" if drawn else "") + "".join(f"\r{line}\x1b[K\n" for line in lines)
                 + "\x1b[J\x1b[?2026l")
        drawn = sum(max(1, -(-cols(line) // width())) for line in lines)  # rows, as a narrow screen wraps

    try:
        tty.setcbreak(fd)
        term.raw("\x1b[?25l")
        while state.status == "active":
            draw(draw_lines(state))
            state = reduce(state, KEYS.get(read_key(fd)))
    except KeyboardInterrupt:
        state = replace(state, status="cancel")
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        term.raw("\x1b[?25h")
    if state.status == "cancel":
        draw([f"{term.s.paint(term.s.g('cancel'), 'destructive')}  {title}  {term.s.paint('cancelled', 'muted-foreground')}"])
        raise KeyboardInterrupt
    draw([])  # the caller prints the one-line answer
    return state


def multiselect(term, title, options, initial, needs=None, back=False, brings=None, heads=None):
    """Pick names from options on a raw terminal. needs: {name: [names it requires]}; ticking one ticks
    those too, and unticking one unticks what requires it. brings: {name: [names ticked with it]}, which
    can then be unticked alone. heads: {name: the heading over its row}. With back, ← returns None."""
    index = {option[0]: i for i, option in enumerate(options)}
    edges = tuple(tuple(index[r] for r in (needs or {}).get(o[0], []) if r in index) for o in options)
    along = tuple(tuple(index[r] for r in (brings or {}).get(o[0], []) if r in index) for o in options)
    start = closure([index[n] for n in initial if n in index], lambda i: edges[i])
    state = Pick(len(options), picked=frozenset(start), needs=edges, brings=along, can_back=back)
    over = {index[name]: text for name, text in (heads or {}).items() if name in index}
    state = interact(term, title, state, lambda st: render(term.s, title, options, st, over))
    return None if state.status == "back" else [options[i][0] for i in sorted(state.picked)]


def choose(term, title, options, change="", back=False, start=None, help_text="", gap=False):
    """One name from options on a raw terminal, the cursor first on start. With change (the hint for →),
    returns (name, whether → ended it) instead. With back, ← returns None."""
    names = [o[0] for o in options]
    state = Pick(len(options), cursor=names.index(start) if start in names else 0, can_change=bool(change), can_back=back)
    state = interact(term, title, state, lambda st: render_choice(term.s, title, options, st, change, help_text, gap))
    if change:
        return options[state.cursor][0], state.status == "change"
    return None if state.status == "back" else options[state.cursor][0]


def ask_text(term, label, help_text, example="", secret=False, pattern=None, default="", rows=(), gap=False):
    """One answer typed on the terminal, on the rail: the question, what it is for, then rows, each
    (name, text) in two columns, as where to get the answer and what to do there; an address among them
    is a link. Secrets don't echo. Asks again while the answer doesn't match pattern; an empty answer
    means default, or later without one. Collapses to one line when done."""
    s, drawn = term.s, 0

    def line(text=""):
        nonlocal drawn
        term.write(text)
        drawn += max(1, -(-cols(text) // width()))  # an address longer than the screen takes two rows

    bar = s.paint(s.g("bar"), "primary")
    if gap:
        line(s.paint(s.g("bar"), "border"))
    line(f"{s.paint(s.g('active'), 'primary')}  {s.paint(label, 'bold')}")
    line(bar)
    for part in wrap(help_text, width() - 4) if help_text else []:
        line(f"{bar}  {s.paint(part, 'muted-foreground')}")
    pad = max((len(name) for name, _ in rows), default=0) + 2
    for i, (name, text) in enumerate(rows):
        if i == 0 and help_text:
            line(bar)
        address = text.startswith("https://") and " " not in text
        for j, part in enumerate([text] if address else wrap(text, width() - 4 - pad)):
            line(f"{bar}  {s.paint((name if j == 0 else '').ljust(pad), 'bold')}{s.paint(s.link(part), 'primary') if address else part}")
    line(bar)
    while True:
        term.raw(f"{bar}  {s.paint(s.g('pointer'), 'primary')} ")
        value = (getpass.getpass("", stream=term.stream) if secret else sys.stdin.readline().rstrip("\n")).strip()
        drawn += 1 if secret else max(1, -(-(5 + cols(value)) // width()))  # a long answer wraps
        if not value or not pattern or re.search(pattern, value):
            break
        line(f"{bar}  {s.paint(s.g('warn'), 'warning')} " + s.paint(fit("That doesn't look right" + (f": it looks like {example}" if example else ""), width() - 6, s), "warning"))
    value = value or default
    if s.animate:
        term.raw(f"\x1b[{drawn}A\r\x1b[J")
    if value:
        term.mark("done", "success", f"{label}  {s.paint('saved' if secret else value, 'muted-foreground')}")
    else:
        term.mark("skip", "muted-foreground", s.paint(f"{label}  later", "muted-foreground"))
    return value
