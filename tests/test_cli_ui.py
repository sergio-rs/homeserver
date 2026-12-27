"""cli/ui.py: what the terminal can do, glyphs, the multiselect's keys, steps, and --json staying clean."""
import contextlib
import io
import json
import math
import os
import re
import pty
import runpy
import select
import signal
import sys
import tempfile
import termios
import time
import tty
import unittest
from pathlib import Path
from dataclasses import replace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
hs = runpy.run_path(str(ROOT / "homeserver"))
# These tests are about what ships: the modules a developer keeps in this checkout's local/stacks/ stay out.
hs["main"].__globals__["local_stacks"] = lambda root=ROOT, own=hs["local_stacks"]: [] if root == ROOT else own(root)
hs["main"].__globals__["as_root"] = lambda: False  # the tests run the CLI wherever they are, a root container included
# Nor what a developer has changed in this checkout: that is for doctor on a server.
hs["main"].__globals__["shipped_files_changed"] = lambda root, own=hs["shipped_files_changed"]: [] if root == ROOT else own(root)
ui = hs["ui"]
MODULES = hs["load_modules"]()
UTF8 = {"LANG": "en_US.UTF-8", "TERM": "xterm-256color"}


class DetectTests(unittest.TestCase):
    def test_capability_table(self):
        table = [  # (env, tty, stdin_tty, kwargs) -> (color, unicode, animate, interactive)
            (UTF8, True, True, {}, (True, True, True, True)),
            (UTF8, False, False, {}, (False, True, False, False)),
            ({**UTF8, "NO_COLOR": "1"}, True, True, {}, (False, True, True, True)),
            ({**UTF8, "NO_COLOR": "1", "FORCE_COLOR": "1"}, True, True, {}, (False, True, True, True)),
            ({**UTF8, "NO_COLOR": ""}, True, True, {}, (True, True, True, True)),
            ({**UTF8, "FORCE_COLOR": "1"}, False, False, {}, (True, True, False, False)),
            ({**UTF8, "TERM": "dumb"}, True, True, {}, (False, True, False, True)),
            ({**UTF8, "CI": "true"}, True, True, {}, (True, True, True, False)),
            (UTF8, True, True, {"no_color": True}, (False, True, True, True)),
            (UTF8, True, True, {"ask": False}, (True, True, True, False)),
            (UTF8, True, False, {}, (True, True, True, False)),
            ({**UTF8, "FORCE_COLOR": "1"}, True, True, {"plain": True}, (False, False, False, False)),
        ]
        for env, tty, stdin_tty, kw, want in table:
            with self.subTest(env=env, tty=tty, kw=kw):
                s = ui.detect(env, tty, stdin_tty, **kw)
                self.assertEqual((s.color, s.unicode, s.animate, s.interactive), want)

    def test_unicode_needs_a_utf8_locale_and_not_the_linux_console(self):
        cases = [({"LANG": "en_US.UTF-8"}, True), ({"LANG": "C"}, False), ({}, False),
                 ({"LC_ALL": "es_ES.utf8", "LANG": "C"}, True), ({"LANG": "en_US.UTF-8", "TERM": "linux"}, False),
                 # what Python makes of LANG=C at startup (PEP 538)
                 ({"LANG": "C", "LC_CTYPE": "C.UTF-8"}, False), ({"LANG": "en_US.UTF-8", "LC_CTYPE": "C.UTF-8"}, True)]
        for env, want in cases:
            with self.subTest(env):
                self.assertEqual(ui.detect(env, True).unicode, want)


class BackgroundTests(unittest.TestCase):
    """Where COLORFGBG doesn't say, the CLI asks the terminal its background (OSC 11) and paints for it."""
    DA1 = b"\x1b[?62;1;4c"

    def test_the_answer_says_light_or_dark_by_the_colour_in_it(self):
        table = [  # recorded from real terminals, then the forms the others take
            (b"\x1b]11;rgb:ffff/ffff/ffff\x1b\\\x1b[?64;1;2;6;9;15;17;18;21;22;28c", True),  # xterm, white
            (b"\x1b]11;rgb:1010/1010/1010\x1b\\\x1b[?62;52;c", False),  # kitty, near black
            (b"\x1b]11;rgb:1111/1111/1212\x1b\\\x1b[?62;1;4c", False),  # konsole, dark grey
            (b"\x1b]11;rgb:fd/f6/e3\x07" + self.DA1, True),  # Solarized light, two digits, ended with BEL
            (b"\x1b]11;rgb:00/2b/36\x07" + self.DA1, False),  # Solarized dark
            (b"\x1b]11;rgb:f/f/f\x1b\\", True), (b"\x1b]11;rgba:ffff/ffff/ffff/ffff\x1b\\", True),
            (b"\x1b]11;rgb:FFFF/FFFF/FFFF\x1b\\", True),
            (b"\x1b[?1;2;4c", None),  # tmux in a new session's first instant: DA1 only
            (b"", None), (b"\x1b]11;?\x1b\\" + self.DA1, None), (b"rgb:ffff/ffff/ffff", None),
        ]
        for reply, want in table:
            with self.subTest(reply):
                self.assertIs(ui.parse_background(reply), want)

    def test_colorfgbg_wins_over_the_answer(self):
        accent = lambda env, light: ui.detect(env, True, light=light).paint("x", "primary")
        light, dark = "\x1b[38;5;25mx\x1b[0m", "\x1b[38;5;110mx\x1b[0m"
        self.assertEqual([accent(UTF8, True), accent(UTF8, False), accent(UTF8, None)], [light, dark, dark])
        self.assertEqual(accent({**UTF8, "COLORFGBG": "15;0"}, True), dark)
        self.assertEqual(accent({**UTF8, "COLORFGBG": "0;15"}, False), light)

    def ask(self, answer, timeout=2.0, background=False):
        """ask_background() in a child on a real terminal (a pty), with this test as the terminal: answer
        is what it sends back once asked, in pieces. Returns (the result, whether the terminal's settings
        are as before, what was left unread, what the child wrote to the terminal, seconds)."""
        result_r, result_w = os.pipe()
        start = time.monotonic()
        pid, fd = pty.fork()
        if pid == 0:
            try:
                before = termios.tcgetattr(0)
                if background:  # a job of its own, which the terminal doesn't have in front
                    job = os.fork()
                    if job == 0:
                        os.setpgid(0, 0)
                        os.write(result_w, json.dumps([ui.ask_background(timeout), True, ""]).encode())
                        os._exit(0)
                    _, status = os.waitpid(job, os.WUNTRACED)
                    if os.WIFSTOPPED(status):
                        os.write(result_w, b'"stopped"')
                        os.kill(job, signal.SIGKILL)
                    os._exit(0)
                light = ui.ask_background(timeout)
                same = termios.tcgetattr(0) == before
                tty.setcbreak(0)
                left = os.read(0, 1024) if select.select([0], [], [], 0.1)[0] else b""
                os.write(result_w, json.dumps([light, same, left.decode("latin-1")]).encode())
            finally:
                os._exit(0)
        os.close(result_w)
        self.addCleanup(os.close, fd)
        self.addCleanup(os.close, result_r)
        self.addCleanup(self.reap, pid)
        asked, got, end = b"", b"", start + 10
        while True:
            ready = select.select([fd, result_r], [], [], max(0, end - time.monotonic()))[0]
            self.assertTrue(ready, f"no result; the terminal got {asked!r}")
            if fd in ready:
                try:
                    asked += os.read(fd, 1024)
                except OSError:
                    pass
                if asked.endswith(b"\x1b[c"):
                    for piece in answer:
                        os.write(fd, piece)
                        time.sleep(0.02)
            if result_r in ready:
                chunk = os.read(result_r, 1024)
                if not chunk:
                    break
                got += chunk
        took = time.monotonic() - start
        return ("stopped", None, None, asked, took) if got == b'"stopped"' else (*json.loads(got), asked, took)

    @staticmethod
    def reap(pid):
        try:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass

    def test_asking_a_real_terminal(self):
        table = [  # (what the terminal sends back, in pieces) -> its background
            ([b"\x1b]11;rgb:ffff/ffff/", b"ffff\x1b\\" + self.DA1], True),
            ([b"\x1b]11;rgb:1010/1010/1010\x07" + self.DA1], False),
            ([self.DA1], None),  # a terminal that doesn't know OSC 11 still answers DA1, at once
        ]
        for answer, want in table:
            with self.subTest(answer):
                light, same, left, asked, took = self.ask(answer)
                self.assertEqual((light, same, left), (want, True, ""))
                self.assertEqual(asked, b"\x1b]11;?\x1b\\\x1b[c")
                self.assertLess(took, 1, "the DA1 answer ends the wait, not the timeout")

    def test_a_terminal_that_never_answers_costs_the_timeout_and_no_more(self):
        light, same, left, asked, took = self.ask([], timeout=0.3)
        self.assertEqual((light, same, left), (None, True, ""))
        self.assertTrue(asked)
        self.assertTrue(0.3 <= took < 2, took)

    def test_a_job_in_the_background_never_touches_the_terminal(self):
        light, _, _, asked, _ = self.ask([self.DA1], background=True)
        self.assertEqual((light, asked), (None, b""))

    def test_the_cli_asks_only_where_the_answer_changes_the_colours(self):
        """Never with --json, a stream that isn't a terminal, no colour, 16 colours, COLORFGBG or CI."""
        terminal = type("Terminal", (io.StringIO,), {"isatty": lambda self: True})
        base = {"LANG": "en_US.UTF-8", "TERM": "xterm-256color"}
        table = [  # (argv before the command, env, which of stdin, stdout, stderr are terminals) -> the light primary, where asked
            ([], base, (1, 1, 1), "38;5;25"),
            ([], {**base, "TERM": "xterm", "COLORTERM": "truecolor"}, (1, 1, 1), "38;2;46;100;166"),
            (["--json"], base, (1, 1, 1), False),
            (["--no-color"], base, (1, 1, 1), False),
            ([], {**base, "NO_COLOR": "1"}, (1, 1, 1), False),
            ([], base, (0, 1, 1), False), ([], base, (1, 0, 1), False), ([], base, (1, 1, 0), False),
            ([], {**base, "FORCE_COLOR": "1"}, (1, 0, 1), False),
            ([], {**base, "TERM": "xterm"}, (1, 1, 1), False),
            ([], {**base, "TERM": "dumb", "COLORTERM": "truecolor", "FORCE_COLOR": "1"}, (1, 1, 1), False),
            ([], {**base, "COLORFGBG": "15;0"}, (1, 1, 1), False),
            ([], {**base, "CI": "true"}, (1, 1, 1), False),
        ]
        for argv, env, ttys, want in table:
            with self.subTest(argv=argv, env=env, ttys=ttys):
                stdin, stdout, stderr = ((terminal if on else io.StringIO)() for on in ttys)
                with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(ui, "ask_background", return_value=True) as asked, \
                        mock.patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    hs["main"]([*argv, "modules"])
                self.assertEqual(asked.called, bool(want))
                if want:  # the answer reaches what is printed
                    self.assertIn(f"\x1b[{want}m", stdout.getvalue())


class GlyphTests(unittest.TestCase):
    def test_every_glyph_has_an_ascii_fallback(self):
        for name, (uni, ascii_) in ui.GLYPHS.items():
            with self.subTest(name):
                self.assertTrue(ascii_.isascii() and ascii_)
                self.assertEqual(ui.Style(unicode=True).g(name), uni)
                self.assertEqual(ui.Style(unicode=False).g(name), ascii_)
        self.assertTrue(ui.SPINNER[1].isascii())

    def test_the_accent_and_the_edge_in_what_the_terminal_takes(self):
        cases = [({**UTF8, "COLORTERM": "truecolor"}, "38;2;116;167;232", "38;2;115;115;115"), ({**UTF8, "COLORTERM": "24bit"}, "38;2;116;167;232", "38;2;115;115;115"),
                 (UTF8, "38;5;110", "38;5;243"), ({**UTF8, "TERM": "xterm"}, "94", "90"),
                 ({**UTF8, "COLORTERM": "truecolor", "COLORFGBG": "0;15"}, "38;2;46;100;166", "38;2;115;115;115"),
                 ({**UTF8, "COLORFGBG": "0;default;7"}, "38;5;25", "38;5;243"), ({**UTF8, "COLORTERM": "truecolor", "COLORFGBG": "15;0"}, "38;2;116;167;232", "38;2;115;115;115"),
                 ({**UTF8, "TERM": "xterm", "COLORFGBG": "0;15"}, "94", "90")]
        for env, accent, edge in cases:
            with self.subTest(env):
                s = ui.detect(env, True)
                self.assertEqual((s.paint("x", "primary"), s.paint("x", "border")), (f"\x1b[{accent}mx\x1b[0m", f"\x1b[{edge}mx\x1b[0m"))
        self.assertEqual(ui.detect({**UTF8, "COLORTERM": "truecolor", "NO_COLOR": "1"}, True).paint("x", "primary"), "x")


class PaletteTests(unittest.TestCase):
    """Every colour comes from ui.PALETTE, and the palette is the brand's tokens (docs/brand.md)."""
    ROOT = Path(__file__).resolve().parent.parent
    CUBE = [(r, g, b) for r in (0, 95, 135, 175, 215, 255) for g in (0, 95, 135, 175, 215, 255) for b in (0, 95, 135, 175, 215, 255)] \
        + [(8 + 10 * n,) * 3 for n in range(24)]  # colours 16 to 255: the cube, then the greys
    CARD, BLACK, WHITE = "#171717", "#000000", "#ffffff"
    # The tokens the CLI prints, as docs/brand.md gives them: (lightness, chroma, hue) on dark and on light.
    TOKENS = {"primary": ((.72, .11, 255), (.50, .12, 255)), "success": ((.76, .12, 155), (.50, .10, 155)), "warning": ((.82, .12, 85), (.55, .11, 75)),
              "destructive": ((.704, .191, 22.216), (.577, .245, 27.325)), "border": ((.556, 0, 0), (.556, 0, 0))}

    @staticmethod
    def srgb(lightness, chroma, hue):
        """An oklch colour as #rrggbb, cut to what a screen has."""
        a, b = chroma * math.cos(math.radians(hue)), chroma * math.sin(math.radians(hue))
        l, m, s = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3, (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3, (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
        linear = (4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s, -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s)
        return "#%02x%02x%02x" % tuple(round(255 * (12.92 * n if n <= 0.0031308 else 1.055 * n ** (1 / 2.4) - 0.055)) for n in (min(1, max(0, n)) for n in linear))

    @staticmethod
    def contrast(one, other):
        """WCAG's contrast ratio of two #rrggbb colours."""
        def light(shade):
            parts = [n / 255 for n in bytes.fromhex(shade[1:])]
            r, g, b = [n / 12.92 if n <= 0.03928 else ((n + 0.055) / 1.055) ** 2.4 for n in parts]
            return 0.2126 * r + 0.7152 * g + 0.0722 * b
        high, low = sorted((light(one), light(other)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    def test_the_colours_are_the_brands_tokens(self):
        self.assertEqual({name: (dark[1], light[1]) for name, (_, dark, light) in ui.PALETTE.items()},
                         {name: (self.srgb(*dark), self.srgb(*light)) for name, (dark, light) in self.TOKENS.items()})
        doc = (self.ROOT / "docs/brand.md").read_text()
        for name, (_, *sides) in ui.PALETTE.items():
            for _, shade in sides:
                self.assertIn(shade, doc, name)
        source = (self.ROOT / "cli/ui.py").read_text()
        for dark, light in self.TOKENS.values():
            for lightness, chroma, hue in (dark, light):
                self.assertIn(f"oklch({lightness * 100:g}% {str(chroma).lstrip('0') if chroma else '0'} {hue:g})", source)

    def test_the_logo_is_in_the_brands_colours(self):
        rack = {"#2a2e34", "#4d535a", "#9a9fa6", "#dadee3", "#767b81"}  # its body, units, bars, the bright bar, a light that is off
        night = {"#16203a", "#1c2a4a", "#24365c", "#3d5580"}  # its sky, from the top down, and the hills
        allowed = rack | night | {"#171717", "#fafafa", "#0a0a0a", "#404040", "#a1a1a1", ui.PALETTE["primary"][1][1], ui.PALETTE["success"][1][1]}
        doc = (self.ROOT / "docs/brand.md").read_text()
        self.assertEqual({shade for shade in rack | night if shade in doc}, rack | night, "docs/brand.md names the rack's and the night's colours")
        for name in ("logo-dark.svg", "logo-light.svg"):
            fills = set(re.findall(r'(?:fill|stroke)="(#[0-9a-f]{6})"', (self.ROOT / "docs/images" / name).read_text()))
            self.assertLessEqual(fills, allowed, name)
            self.assertIn(ui.PALETTE["primary"][1][1], fills, "the roof is the primary")

    def test_the_readme_recording_is_made_in_the_same_colours(self):
        tape = (self.ROOT / "docs/images/demo.tape").read_text()
        theme = json.loads(re.search(r"^Set Theme (\{.*\})$", tape, re.M).group(1))
        dark = {name: shades[1][1] for name, shades in ui.PALETTE.items()}
        self.assertEqual((theme["background"], theme["foreground"]), (self.CARD, "#fafafa"))
        self.assertEqual([theme[key] for key in ("brightBlue", "green", "yellow", "red", "brightBlack")], [dark[name] for name in ("primary", "success", "warning", "destructive", "border")])
        self.assertIn("COLORTERM=truecolor", tape, "or the recording shows the 256-colour steps")

    def test_each_colour_has_its_three_depths_and_the_256_one_is_the_nearest_there_is(self):
        self.assertEqual({name: shades[0] for name, shades in ui.PALETTE.items()}, {"primary": "94", "success": "32", "warning": "33", "destructive": "31", "border": "90"})
        for name, (_, *sides) in ui.PALETTE.items():
            for index, shade in sides:
                with self.subTest(name, shade=shade):
                    wanted = tuple(bytes.fromhex(shade[1:]))
                    nearest = min(range(240), key=lambda i: sum((a - b) ** 2 for a, b in zip(self.CUBE[i], wanted)))
                    self.assertEqual(index, 16 + nearest)

    def test_each_colour_reads_on_the_background_it_is_for(self):
        """4.5 to 1 is what WCAG asks of text. The border is one grey for both sides, and the 256 steps are what that set has."""
        step = lambda index: "#%02x%02x%02x" % self.CUBE[index - 16]
        for name, (_, (dark_index, dark), (light_index, light)) in ui.PALETTE.items():
            with self.subTest(name):
                floor = 3.5 if name == "border" else 4.5
                self.assertGreaterEqual(min(self.contrast(dark, self.CARD), self.contrast(dark, self.BLACK)), floor)
                self.assertGreaterEqual(self.contrast(light, self.WHITE), 4.5)
                self.assertGreaterEqual(min(self.contrast(step(dark_index), self.CARD), self.contrast(step(dark_index), self.BLACK)), floor)
                self.assertGreaterEqual(self.contrast(step(light_index), self.WHITE), 4.5)

    def test_what_a_colour_says_is_never_said_by_the_primary(self):
        for depth in (0, 1, 2):
            for light in (False, True):
                codes = [ui.Style(color=True, depth=depth, light=light).code(name) for name in ("primary", "success", "warning", "destructive")]
                self.assertEqual(len(set(codes)), 4, codes)

    def test_no_colour_is_written_anywhere_else(self):
        """A colour code or a colour's old name outside the palette is a second palette."""
        sources = [self.ROOT / "homeserver", *sorted((self.ROOT / "cli").glob("*.py")), *sorted((self.ROOT / "scripts").glob("*.py")),
                   *sorted((self.ROOT / "scripts").glob("*.sh")), *sorted((self.ROOT / "services").rglob("*.py"))]
        self.assertGreater(len(sources), 20)
        code = re.compile(r"""(?:\\x1b|\\033|\\e)\[[0-9;]*[1-9][0-9;]*m|["';](?:38|48);[25];|\btput +(?:setaf|setab)""")
        name = re.compile(r"""(["'])(?:red|green|yellow|blue|gray|grey|amber|alarm|accent|edge|dim)\1""")
        for path in sources:
            text = path.read_text()
            if path.name == "ui.py":
                for start, end in (("ATTRS = {", "ANSI = re.compile"), ("    def code(self", "    def link(self")):  # the palette, and what writes its codes
                    text = text[:text.index(start)] + text[text.index(end):]
                self.assertNotIn("PALETTE = {", text)
            if path.suffix == ".sh":  # a shell script can't read the palette: it may write its 16-colour codes, which the terminal shades
                text = re.sub(r"\\e\[(?:%s)m" % "|".join(shades[0] for shades in ui.PALETTE.values()), "", text)
            for line in text.splitlines():
                self.assertIsNone(code.search(line), f"{path.name}: {line.strip()[:120]}")
                self.assertIsNone(name.search(line), f"{path.name}: {line.strip()[:120]}")
        used = set(re.findall(r"""(?:paint|mark|row|lines|note)\([^\n]*["']([a-z-]+)["']\)""", (self.ROOT / "homeserver").read_text())) & (set(ui.PALETTE) | set(ui.ATTRS))
        self.assertEqual(used, set(ui.PALETTE) | set(ui.ATTRS))


def press(state, *raw):
    for key in raw:
        state = ui.reduce(state, ui.KEYS.get(key))
    return state


class PanelTests(unittest.TestCase):
    TEXT, TIP = "Pick what you want to run. I'll set up the rest.", "enter takes what's under the cursor"

    def panel(self, room, parts=("init", "v2026.11.5"), **style):
        out = io.StringIO()
        term = ui.Term(ui.Style(**{"unicode": True, **style}), out)
        with mock.patch.object(ui, "width", return_value=room), mock.patch.object(ui.time, "sleep") as sleep:
            term.panel("homeserver", list(parts), self.TEXT, self.TIP)
        self.assertTrue(term.rail)
        return out.getvalue(), [call.args[0] for call in sleep.call_args_list]

    def test_the_box_at_80_columns(self):
        text, sleeps = self.panel(80)
        self.assertEqual(text.splitlines(), [
            "╭─ ● homeserver ── init ── v2026.11.5 ───────────────────────────────────╮",
            "│  Pick what you want to run. I'll set up the rest.                      │",
            "╰────────────────────────────────── enter takes what's under the cursor ─╯",
            ""])
        self.assertEqual(sleeps, [])
        self.assertEqual(self.panel(200)[0], text, "no wider than this on a wide screen")

    def test_ascii_where_the_terminal_has_no_unicode(self):
        self.assertEqual(self.panel(80, parts=("init (dry run)",), unicode=False)[0].splitlines(), [
            "+- * homeserver -- init (dry run) ---------------------------------------+",
            "|  Pick what you want to run. I'll set up the rest.                      |",
            "+---------------------------------- enter takes what's under the cursor -+",
            ""])

    def test_a_narrow_terminal_drops_the_tip_then_the_version_and_wraps_the_text(self):
        self.assertEqual(self.panel(59)[0].splitlines(), [
            "╭─ ● homeserver ── init ── v2026.11.5 ───────────────────╮",
            "│  Pick what you want to run. I'll set up the rest.      │",
            "╰────────────────────────────────────────────────────────╯",
            ""])
        self.assertEqual(self.panel(40, parts=("init (dry run)", "v2026.11.5"))[0].splitlines(), [
            "╭─ ● homeserver ── init (dry run) ────╮",
            "│  Pick what you want to run. I'll    │",
            "│  set up the rest.                   │",
            "╰─────────────────────────────────────╯",
            ""])
        for room in range(40, 100):
            with self.subTest(room):
                lines = self.panel(room)[0].splitlines()[:-1]
                self.assertEqual({ui.cols(line) for line in lines}, {min(room - 1, 74)})
                self.assertEqual(self.TIP in lines[-1], room >= 61)

    def test_under_40_columns_it_is_the_plain_first_line(self):
        self.assertEqual(self.panel(39, parts=("init (dry run)", "v2026.11.5"))[0].splitlines(), ["┌  homeserver init (dry run) v2026.11.5", "│"])

    def test_the_dot_lights_up_where_the_terminal_animates_in_colour(self):
        text, sleeps = self.panel(80, color=True, animate=True, depth=1)
        self.assertEqual(len(sleeps), 2)
        self.assertTrue(0.4 <= sum(sleeps) <= 0.5, sleeps)
        dots = [line.split("●")[0].split(" ")[-1] for line in text.split("\x1b[4A\r")]
        self.assertEqual(dots, ["\x1b[38;5;243m", "\x1b[2;38;5;110m", "\x1b[38;5;110m"])
        self.assertEqual(text.count("\x1b[4B\r"), 2)
        self.assertEqual(text.count("│"), 2, "only the top line is drawn again")
        for style in ({"color": True}, {"animate": True}):
            still, sleeps = self.panel(80, **style)
            self.assertEqual((sleeps, "\x1b[4A" in still), ([], False))
        self.assertNotIn("\x1b", self.panel(80, animate=True)[0])


class RedrawTests(unittest.TestCase):
    def test_a_key_press_redraws_over_the_old_frame_without_blanking_it_first(self):
        out = io.StringIO()
        term = ui.Term(ui.Style(unicode=True), out)
        options = [("a", "", "One", "first", "x"), ("b", "", "Two", "second", "y")]
        with mock.patch("termios.tcgetattr"), mock.patch("termios.tcsetattr"), mock.patch("tty.setcbreak"), \
                mock.patch.object(ui.sys.stdin, "fileno", return_value=0), \
                mock.patch.object(ui, "read_key", side_effect=[b"\x1b[B", b"\r"]):
            ui.multiselect(term, "Pick", options, [])
        frames = [f.split("\x1b[?2026l")[0] for f in out.getvalue().split("\x1b[?2026h")[2:]]  # after the first key
        self.assertTrue(frames)
        for frame in frames:
            self.assertTrue(frame.endswith("\x1b[J"), "only what's left below is cleared, at the end")
            self.assertEqual(frame.count("\x1b[J"), 1)


class MultiselectTests(unittest.TestCase):
    def test_down_space_enter_picks_the_second(self):
        state = press(ui.Pick(3), b"\x1b[B", b" ", b"\r")
        self.assertEqual((state.picked, state.status), ({1}, "done"))

    def test_vim_keys_wrap_around(self):
        self.assertEqual(press(ui.Pick(3), b"k").cursor, 2)
        self.assertEqual(press(ui.Pick(3), b"j", b"j", b"j").cursor, 0)

    def test_space_toggles_and_a_toggles_all(self):
        self.assertEqual(press(ui.Pick(3), b" ", b" ").picked, frozenset())
        self.assertEqual(press(ui.Pick(3, picked=frozenset({0})), b"a").picked, {0, 1, 2})
        self.assertEqual(press(ui.Pick(3), b"a", b"a").picked, frozenset())

    def test_esc_and_ctrl_c_cancel_and_other_keys_do_nothing(self):
        for key in (b"\x1b", b"\x03"):
            self.assertEqual(press(ui.Pick(2), key).status, "cancel")
        self.assertEqual(press(ui.Pick(2), b"x", b"\x1b[C"), ui.Pick(2))

    def test_ticking_a_child_ticks_its_parent_and_unticking_a_parent_unticks_children(self):
        tree = ui.Pick(3, needs=((), (0,), (1,)))  # 0 <- 1 <- 2
        self.assertEqual(press(tree, b"j", b"j", b" ").picked, {0, 1, 2})
        self.assertEqual(press(tree, b"j", b"j", b" ", b"k", b"k", b" ").picked, frozenset())
        self.assertEqual(press(tree, b" ", b"j", b"j", b" ", b"k", b" ").picked, {0})

    def test_the_checklist_says_what_a_space_ticked_or_unticked_along_and_why(self):
        options = [("media", "", "Films", "t", "s"), ("media+subs", "", "Subtitles", "t", "s"), ("automation", "", "Requests", "t", "s")]
        start = ui.Pick(3, cursor=2, needs=((), (0,), (0,)), brings=((1,), (), ()))
        on = ui.reduce(start, "toggle")
        self.assertEqual(ui.along(options, on), "Also ticked: Films (Requests needs it)")
        self.assertEqual(ui.along(options, ui.reduce(replace(start, cursor=0), "toggle")), "Also ticked: Subtitles (comes with Films)")
        everything = replace(on, picked=frozenset({0, 1, 2}), cursor=0)
        self.assertEqual(ui.along(options, ui.reduce(everything, "toggle")), "Also unticked: Subtitles, Requests (they need Films)")
        for quiet in (start, ui.reduce(on, "toggle"), ui.reduce(on, "all")):  # nothing moved besides the row itself
            self.assertEqual(ui.along(options, quiet), "")
        with mock.patch.object(ui, "width", return_value=40):
            lines = [ui.ANSI.sub("", line) for line in ui.render(ui.Style(), "What do you want?", options, on)]
        self.assertIn("|    Also ticked: Films (Requests needs", lines)
        self.assertIn("|    it)", lines)

    def test_render_draws_a_module_that_needs_another_as_its_branch(self):
        names = [n for n, m in MODULES.items() if not m.get("always")]
        options = [(n, MODULES[n]["icon"], MODULES[n]["title"], MODULES[n]["tagline"], MODULES[n]["summary"]) for n in names]
        needs = tuple(tuple(names.index(r) for r in MODULES[n].get("requires", [])) for n in names)
        state = ui.Pick(len(names), cursor=names.index("automation"), picked=frozenset({0, 1}), needs=needs)
        lines = ui.render(ui.Style(unicode=True), "Modules", options, state)
        automation = next(line for line in lines if MODULES["automation"]["title"] in line)
        self.assertIn("└ ●", automation)
        self.assertIn("❯", automation)
        self.assertIn("🍿", automation)
        self.assertNotIn("└", next(line for line in lines if MODULES["media"]["title"] in line))
        self.assertNotIn(" automation ", "\n".join(lines))
        self.assertIn(MODULES["automation"]["summary"][:30], "\n".join(lines))
        self.assertIn("enter done", lines[-2])

    def checklist(self):
        options, needs = hs["checklist"](MODULES)
        names = [o[0] for o in options]
        return options, names, tuple(tuple(names.index(r) for r in needs[n]) for n in names)

    def test_unticking_a_module_unticks_its_extras_and_ticking_an_extra_ticks_its_module(self):
        options, names, needs = self.checklist()
        at = lambda name: ui.Pick(len(names), cursor=names.index(name), needs=needs)
        picked = lambda state: {names[i] for i in state.picked}
        self.assertEqual(picked(press(at("automation+agent"), b" ")), {"media", "automation", "automation+agent"})
        everything = press(at("media"), b"a")
        self.assertEqual(picked(press(everything, b" ")) & {"media", "automation", "automation+agent", "automation+emule"}, set())

    def test_ticking_a_module_ticks_its_apps_and_each_unticks_alone(self):
        options, names, needs = self.checklist()
        brings = tuple((names.index("ops+uptime"), names.index("ops+metrics")) if n == "ops" else () for n in names)
        state = press(ui.Pick(len(names), cursor=names.index("ops"), needs=needs, brings=brings), b" ")
        self.assertEqual({names[i] for i in state.picked}, {"ops", "ops+uptime", "ops+metrics"})
        state = press(replace(state, cursor=names.index("ops+metrics")), b" ")
        self.assertEqual({names[i] for i in state.picked}, {"ops", "ops+uptime"})

    def test_an_extra_sits_one_step_further_in_than_its_module(self):
        options, names, needs = self.checklist()
        lines = ui.render(ui.Style(unicode=True), "Modules", options, ui.Pick(len(names), needs=needs))
        row = lambda name: next(line for line in lines if options[names.index(name)][2] in line)
        box = lambda name: row(name).index("○")
        self.assertEqual(box("media"), box("music"))
        self.assertLess(box("media"), box("automation"))
        self.assertLess(box("automation"), box("automation+agent"))
        tagline_at = lambda name: ui.cols(row(name).split(options[names.index(name)][3])[0])
        self.assertEqual(tagline_at("media"), tagline_at("vault"))
        self.assertLess(tagline_at("media"), 40)

    def test_a_row_can_need_one_listed_after_it(self):
        options = [("mine", "", "Mine", "my app", "my app"), ("base", "", "Base", "what it needs", "base")]
        lines = ui.render(ui.Style(unicode=True), "Modules", options, ui.Pick(2, needs=((1,), ())))
        self.assertLess(next(l for l in lines if "Base" in l).index("○"), next(l for l in lines if "Mine" in l).index("○"))

    def test_left_goes_back_only_where_back_is_offered(self):
        self.assertEqual(press(ui.Pick(2, can_back=True), b"\x1b[D").status, "back")
        self.assertEqual(press(ui.Pick(2), b"\x1b[D").status, "active")

    def test_choice_shows_the_line_of_the_option_at_the_cursor(self):
        options = [("a", "", "One", "first", "Includes: films"), ("b", "", "Two", "second", "Includes: money")]
        lines = ui.render_choice(ui.Style(unicode=True), "Start", options, ui.Pick(2, cursor=1, can_back=True))
        text = "\n".join(lines)
        self.assertIn("Includes: money", text)
        self.assertNotIn("Includes: films", text)
        self.assertIn("← back", lines[-2])

    def test_choice_points_at_the_cursor_and_has_no_checkboxes(self):
        options = [("a", "🌟", "Everything", "all of it"), ("b", "🎬", "Just Jellyfin", "films")]
        lines = ui.render_choice(ui.Style(unicode=True), "Start", options, ui.Pick(2, cursor=1))
        self.assertIn("❯", next(line for line in lines if "Just Jellyfin" in line))
        self.assertNotIn("●", "".join(lines))
        self.assertIn("enter choose", lines[-2])

    def test_a_list_taller_than_the_screen_keeps_its_question_and_its_cursor_in_sight(self):
        style, rows = ui.Style(unicode=True), 30
        with mock.patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 24))):
            for cursor in (0, 14, 29):
                state = ui.Pick(rows, cursor=cursor)
                for lines in (ui.render_choice(style, "Language", [(str(i), "", f"Option {i}", "") for i in range(rows)], state),
                              ui.render(style, "Language", [(str(i), "", f"Option {i}", "", "about it") for i in range(rows)], state)):
                    self.assertLess(len(lines), 24)
                    self.assertIn("Language", lines[0])
                    self.assertEqual([f"Option {cursor}" in line for line in lines if "❯" in line], [True])
                    self.assertEqual(("more above" in "".join(lines), "more below" in "".join(lines)), (cursor > 0, cursor < 29))
            short = ui.render_choice(style, "Start", [(str(i), "", f"Option {i}", "") for i in range(6)], ui.Pick(6))
            self.assertNotIn("more", "".join(short))

    def test_render_has_no_emoji_without_unicode(self):
        names = [n for n, m in MODULES.items() if not m.get("always")]
        options = [(n, MODULES[n]["icon"], MODULES[n]["title"], MODULES[n]["tagline"], MODULES[n]["summary"]) for n in names]
        lines = ui.render(ui.Style(), "Modules", options, ui.Pick(len(names)))
        self.assertTrue(all(line.isascii() for line in lines), lines)


class StepTests(unittest.TestCase):
    def term(self):
        stream = io.StringIO()
        return ui.Term(ui.Style(), stream), stream

    def test_a_failed_step_shows_the_last_lines_of_its_output(self):
        term, stream = self.term()
        with term.step("wire it") as step:
            code = step.follow([sys.executable, "-c", "for i in range(20): print('line', i)\nraise SystemExit(3)"], ROOT)
        self.assertEqual(code, 3)
        text = stream.getvalue()
        self.assertIn("> wire it\n", text)
        self.assertIn("x wire it  exit 3", text)
        self.assertIn("line 19", text)
        self.assertNotIn("line 4\n", text)

    def test_a_passing_step_hides_its_output(self):
        term, stream = self.term()
        with term.step("fine") as step:
            step.follow([sys.executable, "-c", "print('noise')"], ROOT)
        self.assertNotIn("noise", stream.getvalue())
        self.assertRegex(stream.getvalue(), r"\+ fine  \d+\.\ds\n$")


class JsonOutputTests(unittest.TestCase):
    def run_cli(self, *argv, err=None):
        out, err = io.StringIO(), err or io.StringIO()
        with mock.patch.dict(os.environ, {**UTF8, "FORCE_COLOR": "1", "NO_COLOR": ""}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hs["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_json_is_only_json_without_escapes(self):
        for argv in (["modules"], ["setup", "--list"], ["--dry-run", "init", "--modules", "finance"], ["enable", "nope"]):
            with self.subTest(argv):
                _, out, err = self.run_cli("--json", *argv)
                json.loads(out)
                self.assertNotIn("\x1b", out + err)

    def test_init_draws_its_box_on_a_terminal_only(self):
        init = ("--no-color", "--dry-run", "--yes", "init", "--modules", "finance")
        _, out, err = self.run_cli(*init)
        self.assertIn("┌  homeserver init (dry run)\n", err)
        self.assertNotIn("╭", out + err)
        terminal = type("Terminal", (io.StringIO,), {"isatty": lambda self: True})
        with mock.patch.object(ui, "width", return_value=80):
            _, out, err = self.run_cli(*init, err=terminal())
            self.assertTrue(err.startswith("╭─ ● homeserver ── init (dry run) ─"), err[:80])
            self.assertNotIn("┌", err)
            self.assertNotIn("\x1b", err.split("\n\n")[0])
            _, out, err = self.run_cli("--json", *init, err=terminal())
            json.loads(out)
            self.assertNotIn("╭", out + err)

    def test_force_color_colors_the_human_output(self):
        _, out, _ = self.run_cli("modules")
        self.assertIn("\x1b[", out)


class DoctorTests(unittest.TestCase):
    def test_passed_checks_are_reported_apart_from_problems(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "tsdproxy").mkdir()
            (root / "tsdproxy/authkey").write_text("tskey")
            env = {"TZ": "UTC", "PUID": "1", "PGID": "1", "APPDATA_DIR": d, "TS_TAILNET": "t.ts.net",
                   "COMPOSE_PROFILES": "tasks", "AUTO_UPDATE": "yes", "UPDATE_CHANNEL": "releases"}
            found = hs["check"](MODULES, env, root / ".env", docker=False, passed=True)
            self.assertEqual({(f["module"], f["level"]) for f in found if f["level"] == "ok"}, {("core", "ok")})
            self.assertNotIn("ok", {f["level"] for f in hs["check"](MODULES, env, root / ".env", docker=False)})
            term = ui.Term(ui.Style(unicode=True), io.StringIO())
            hs["print_checks"](term, found, MODULES)
            self.assertIn("1 ok · 1 warning", term.stream.getvalue())


class LayoutTests(unittest.TestCase):
    """The grid every report sits on (Term.lines and Term.row): the rail or nothing in column 0, a heading
    in column 3, its rows one step in (the mark in column 6, its text in column 9), the fix under the text,
    and on a terminal a long line goes on under its own text, cut between words only."""
    LONG = [{"level": "warn", "module": "core", "fix": "sudo scripts/docker-api-firewall.sh", "message":
             "Every user and program on this server can read each app's settings, passwords included, through "
             "the read-only Docker API on port 2375: the firewall rule for it is missing"},
            {"level": "info", "module": "media", "message": "No Intel or AMD graphics found, so videos play without hardware help",
             "fix": "fine on most machines; with Intel or AMD graphics, ./homeserver env set QSV_DEVICE /dev/dri/renderD128"},
            {"level": "ok", "module": "media", "message": "ready", "fix": ""},
            {"level": "error", "module": "automation", "message": "Your TorBox or Real-Debrid account: not set yet",
             "fix": "./homeserver init asks for it (or ./homeserver env set TORBOX_API_KEY -, or REAL_DEBRID_API_KEY)"}]
    STYLES = {"colour": ui.Style(color=True, unicode=True, animate=True, depth=2), "no colour": ui.Style(unicode=True, animate=True),
              "ascii": ui.Style(animate=True)}

    def shown(self, style, columns, draw, rail=False):
        term = ui.Term(style, io.StringIO())
        term.rail = rail
        with mock.patch.object(ui, "width", return_value=columns):
            draw(term)
        return [ui.ANSI.sub("", line) for line in term.stream.getvalue().splitlines()]

    def test_wrap_cuts_between_words_only_and_counts_what_shows(self):
        text = "save it with ./homeserver env set TS_AUTHKEY - at https://login.tailscale.com/admin/settings/keys 🎬 now"
        for room in (20, 30, 47, 80):
            lines = ui.wrap(text, room)
            self.assertEqual(" ".join(lines), text)
            self.assertTrue(all(ui.cols(line) <= room or " " not in line for line in lines), (room, lines))
        self.assertEqual(ui.wrap("\x1b[2mone two\x1b[0m three", 20), ["\x1b[2mone two\x1b[0m three"])  # paint takes no room
        self.assertEqual(ui.wrap("", 40), [""])

    def test_no_line_of_a_report_is_longer_than_the_terminal(self):
        for name, style in self.STYLES.items():
            for columns in (80, 120):
                for rail in (False, True):
                    with self.subTest(name, columns=columns, rail=rail):
                        lines = self.shown(style, columns, lambda term: hs["print_checks"](term, self.LONG, MODULES), rail)
                        self.assertLess(max(map(ui.cols, lines)), columns)
                        self.assertEqual(" ".join(" ".join(lines).split()).count("QSV_DEVICE /dev/dri/renderD128"), 1)

    def test_a_long_line_goes_on_under_its_own_text(self):
        lines = self.shown(self.STYLES["no colour"], 80, lambda term: hs["print_checks"](term, self.LONG, MODULES))
        at = lines.index("      ▲  Every user and program on this server can read each app's settings,")
        self.assertEqual(lines[at + 1:at + 4], ["         passwords included, through the read-only Docker API on port 2375: the",
                                                "         firewall rule for it is missing",
                                                "         ⎿ sudo scripts/docker-api-firewall.sh"])
        at = lines.index("         ⎿ fine on most machines; with Intel or AMD graphics, ./homeserver env")
        self.assertEqual(lines[at + 1], "           set QSV_DEVICE /dev/dri/renderD128")

    def test_output_that_is_not_a_terminal_keeps_each_check_on_one_line(self):
        """A pipe or a log has no width: one line per check and per fix, for grep."""
        lines = self.shown(ui.Style(unicode=True), 80, lambda term: hs["print_checks"](term, self.LONG, MODULES))
        self.assertIn("         ⎿ fine on most machines; with Intel or AMD graphics, ./homeserver env set QSV_DEVICE /dev/dri/renderD128", lines)

    def test_doctor_shows_each_module_once_with_what_fails_first(self):
        lines = self.shown(self.STYLES["no colour"], 120, lambda term: hs["print_checks"](term, self.LONG, MODULES))
        heads = [line for line in lines if line.startswith("   ") and line[3:4] != " " and "·" not in line]
        self.assertEqual([head.split(" ", 4)[-1] for head in heads], [MODULES[n]["title"] for n in ("core", "media", "automation")])
        media = lines.index(next(line for line in lines if line.endswith(MODULES["media"]["title"])))
        self.assertEqual([line[:7] for line in lines[media + 1:media + 4]], ["      ◆", "       ", "      ✔"])
        self.assertEqual(lines[media - 1], "")

    def test_init_doctor_setup_and_urls_share_one_grid(self):
        """A heading in column 3, its rows' marks in column 6 and their text in column 9, with the rail before them or without it."""
        env = {"COMPOSE_PROFILES": "media", "TS_TAILNET": "tail1234.ts.net"}
        ctx = lambda term: {"out": term, "ui": term, "modules": MODULES, "presets": hs["load_presets"](), "env": env, "env_path": ROOT / ".env.example"}
        screens = {
            "doctor": (False, lambda term: hs["print_checks"](term, self.LONG, MODULES)),
            "init": (True, lambda term: hs["print_checks"](term, self.LONG, MODULES, summary=False)),
            "setup --list": (False, lambda term: hs["cmd_setup"](mock.Mock(list=True, json=False, modules=[], phase=None, all=False), ctx(term))),
            "urls": (False, lambda term: hs["cmd_urls"](mock.Mock(json=False), ctx(term))),
        }
        for style in ("no colour", "ascii"):
            marks = {ui.Style(unicode=style != "ascii").g(g) for g in ("pass", "warning", "error", "info", "run", "skip")}
            for name, (rail, draw) in screens.items():
                with self.subTest(name, style=style):
                    lines = self.shown(self.STYLES[style], 100, draw, rail)
                    self.assertTrue(lines)
                    lead = "|" if rail and style == "ascii" else "│" if rail else " "
                    for line in filter(None, lines):
                        self.assertEqual(line[:1], lead, line)
                        self.assertEqual(line[1:3].strip(), "", line)
                        if line[3:4] == " ":  # a heading's row: its mark, or what goes on under the mark's text
                            self.assertEqual(line[3:6], "   ", line)
                            if line[6:7] != " ":
                                self.assertIn(line[6:7], marks, line)
                                self.assertEqual((line[7:9], line[9:10] != " "), ("  ", True), line)
                            else:
                                self.assertEqual(line[6:9], "   ", line)
                    if name != "urls":  # its rows are addresses, each beside its module's name
                        self.assertTrue(any(line[6:7] in marks for line in lines), lines)

    def test_a_checks_marks_are_one_family_and_never_sit_under_an_icon(self):
        """Under a module's emoji, a thin letter (i, ✓, !) read as smaller and from another set, and any mark,
        one column wide, sat in the left half of the icon's two. The marks are the filled shapes the steps
        and the panel use, bold, one column on every terminal, and they start where the heading's words do."""
        import unicodedata
        marks = {level: ui.GLYPHS[glyph] for level, (glyph, _) in hs["CHECK_MARKS"].items()}
        self.assertEqual({level: mark[0] for level, mark in marks.items()}, {"error": "✖", "warn": "▲", "info": "◆", "ok": "✔"})
        self.assertEqual(len({mark[1] for mark in marks.values()}), 4)  # in ASCII each still reads apart: x ! i +
        for level, (mark, plain) in marks.items():
            with self.subTest(level):
                self.assertEqual((len(mark), ui.cols(mark), len(plain)), (1, 1, 1))  # one character: no selector after it
                self.assertNotIn(unicodedata.east_asian_width(mark), "WF")
                self.assertIn(ui.GLYPHS[level if level in ("warn", "ok") else {"error": "fail", "info": "active"}[level]][0], (mark,))
        term = ui.Term(self.STYLES["colour"], io.StringIO())
        hs["print_checks"](term, self.LONG, MODULES)
        text = term.stream.getvalue()
        for mark, colour in (("✖", "38;2;255;100;103"), ("▲", "38;2;232;190;98"), ("✔", "38;2;109;200;143"), ("◆", "38;2;116;167;232")):
            self.assertIn(f"\x1b[{colour};1m{mark}\x1b[0m  ", text)
        lines = self.shown(self.STYLES["no colour"], 120, lambda term: hs["print_checks"](term, self.LONG, MODULES))
        head = next(line for line in lines if line.endswith("Movies & series"))
        row = lines[lines.index(head) + 1]
        self.assertEqual((ui.cols(head[:head.index("Movies")]), ui.cols(row[:row.index("◆")]), ui.cols(row[:row.index("No Intel")])), (6, 6, 9))
        self.assertEqual({line[3:5] for line in lines if line[5:6] == " " and line[3:4] != " "} & {"✖ ", "▲ ", "◆ ", "✔ "}, set())

    def test_doctor_never_says_all_is_well_with_a_warning_open(self):
        def closing(found):
            term = ui.Term(ui.Style(unicode=True), io.StringIO())
            ctx = {"out": term, "modules": MODULES, "env": {}, "env_path": Path("/nonexistent/.env")}
            with mock.patch.dict(hs["cmd_doctor"].__globals__, check=lambda *a, **k: found):
                result = hs["cmd_doctor"](mock.Mock(json=False), ctx)
            return [line for line in term.stream.getvalue().splitlines() if line][-1], result["ok"], ctx["exit"]

        ok, warn, error = ({"level": level, "module": "core", "message": "m", "fix": "f"} for level in ("ok", "warn", "error"))
        self.assertEqual(closing([ok]), ("   ✔  Everything looks good.  Next: ./homeserver up", True, 0))
        line, fine, code = closing([ok, warn])
        self.assertNotIn("Everything looks good", line)
        self.assertEqual((line, fine, code), ("   ▲  1 warning worth a look first.  Next: ./homeserver up", True, 0))
        self.assertEqual(closing([warn, warn])[0], "   ▲  2 warnings worth a look first.  Next: ./homeserver up")
        self.assertEqual(closing([ok, warn, error]), ("   ✖  Fix the lines marked with it, then run ./homeserver doctor again", False, 1))

    def test_inits_closing_line_is_on_the_rail_with_an_empty_line_before_the_prompt(self):
        term = ui.Term(self.STYLES["no colour"], io.StringIO())
        term.rail = True
        with mock.patch.object(ui, "width", return_value=40):
            term.outro("All set! Next: ./homeserver up and then setup")
        self.assertEqual(term.stream.getvalue(), "│\n└  All set! Next: ./homeserver up and\n   then setup\n\n")

    def test_a_question_says_where_its_answer_is_found_before_the_input_line(self):
        ask = next(a for a in MODULES["core"]["ask"] if a.get("name") == "TS_AUTHKEY")
        for name, style in self.STYLES.items():
            with self.subTest(name), mock.patch.object(ui.getpass, "getpass", return_value=""):
                lines = self.shown(replace(style, animate=False), 80, lambda term: ui.ask_text(
                    term, ask["label"], ask["help"], ask["example"], True, ask["pattern"], rows=hs["guide"](ask, {}), gap=True))
                bar = "|" if name == "ascii" else "│"
                self.assertLess(max(map(ui.cols, lines)), 80)
                self.assertIn(f"{bar}  Open        https://login.tailscale.com/admin/settings/keys", lines)
                self.assertIn(f"{bar}  Then        Select 'Generate auth key' and turn on 'Reusable'", lines)
                self.assertIn(f"{bar}  Looks like  tskey-auth-...", lines)
                self.assertIn(f"{bar}              (./homeserver up --force) until you add it.", lines)  # under its own text
                self.assertEqual(lines[0], bar)  # an empty line of the rail after the answer above
        linked = ui.Style(color=True, unicode=True, animate=True).link("https://torbox.app/settings")
        self.assertEqual(linked, "\x1b]8;;https://torbox.app/settings\x1b\\https://torbox.app/settings\x1b]8;;\x1b\\")
        self.assertEqual(ui.cols(linked), len("https://torbox.app/settings"))
        self.assertEqual(ui.Style(unicode=True, animate=True).link("https://x.example"), "https://x.example")  # no colour: the address alone

    def test_every_answer_that_comes_from_outside_says_where_it_is_found(self):
        """A secret is made on someone's website: its question has the address, and what to do there."""
        asks = [(n, part) for n, m in MODULES.items() for a in m.get("ask", []) for part in (a.get("choices") or [a])
                if a.get("secret") or part.get("link")]
        self.assertGreaterEqual({part.get("key") or part.get("name") for _, part in asks},
                                {"TS_TAILNET", "TS_AUTHKEY", "TORBOX_API_KEY", "REAL_DEBRID_API_KEY", "CI_RUNNER_TOKEN", "PET_FEEDER_HA_TOKEN"})
        for name, part in asks:
            with self.subTest(name, ask=part.get("key") or part.get("name")):
                self.assertRegex(part.get("link", ""), r"^https://\S+$")
                self.assertTrue(part.get("steps"))
                self.assertIn(part["link"].replace("${TS_TAILNET}", "tail1234.ts.net"), hs["ask_help"](part, {"TS_TAILNET": "tail1234.ts.net"}))
        for _, m in MODULES.items():
            for a in m.get("ask", []):
                if a.get("prompt", True) and "options" not in a:
                    self.assertTrue(a.get("later") or a.get("optional"), a["label"])  # what leaving it for later means

    def test_the_numbered_checklist_has_the_same_headings(self):
        heads = hs["checklist_heads"](MODULES)
        self.assertEqual(list(heads.values()), ["Films, series and music", "Your own things", "Looking after the server"])
        options, _ = hs["checklist"](MODULES)
        self.assertTrue(set(heads) <= {o[0] for o in options})


if __name__ == "__main__":
    unittest.main()
