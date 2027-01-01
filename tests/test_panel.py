"""./homeserver panel: the status board (cli/status.py), the frames it draws (cli/panel.py) against
the files in tests/fixtures/panel/, the live screen on a real terminal, and the host step that puts
it on the first console.

    python3 tests/test_panel.py --write    draws the fixture frames again, after a change to the look
"""
import contextlib
import io
import json
import os
import pty
import re
import runpy
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import fcntl
import threading
import time
import unittest
import unittest.mock
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRAMES = ROOT / "tests/fixtures/panel"
hs = runpy.run_path(str(ROOT / "homeserver"))
# What ships: the modules a developer keeps in this checkout's local/stacks/ stay out.
hs["main"].__globals__["local_stacks"] = lambda root=ROOT, own=hs["local_stacks"]: [] if root == ROOT else own(root)
hs["main"].__globals__["as_root"] = lambda: False
panel, ui = hs["panel"], hs["ui"]
status, collect = panel.status, panel.collect
MODULES = hs["load_modules"]()
BARE = Path(tempfile.mkdtemp())  # a repo root without a local/status.toml
ENV = {"COMPOSE_PROFILES": "media,automation,subtitles,music,vault,photos,finance,tasks,home,sync,ops,uptime,metrics,backups",
       "DEBRID_MOUNT": "/srv/debrid", "TORBOX_API_KEY": "k"}
NOW = datetime(2026, 11, 26, 23, 0, tzinfo=timezone.utc).timestamp()
GB = 2**30
UNICODE, CONSOLE, ASCII = ({"LANG": "en_US.UTF-8", "TERM": "xterm"}, {"LANG": "C.UTF-8", "TERM": "linux"},
                           {"LANG": "C", "TERM": "xterm"})
# What the Debian console fonts (Lat15) can draw, beside ASCII and Latin-1: read from Lat15-Fixed16
# and Lat15-TerminusBold32x16.
CONSOLE_FONT = set("─━│╭╮╰╯●▲▼✗→·…°")
BOOTSTRAP = (ROOT / "scripts/bootstrap-host.sh").read_text()
PANEL_STEP = re.search(r'^step "Status panel.*?(?=^step )', BOOTSTRAP, re.S | re.M).group(0)
HELPERS = "".join(re.search(rf"^{name}\(\) .*\n", BOOTSTRAP, re.M).group(0) for name in ("env_value",))


def look(env=UNICODE, color=False):
    style = ui.detect({**env, **({"FORCE_COLOR": "1"} if color else {})}, False)
    return panel.Look(style, env)


def document(changes=None, mounted=True, silent=(), env=ENV, root=BARE):
    """The panel's document for a server with every container of the board running, then changes:
    {container: "exited" | "unhealthy" | "restarting" | "gone"}. silent: words of providers' addresses that don't answer."""
    listed = status.board(MODULES, env, root)
    containers = {name: {"Names": [f"/{name}"], "State": "running", "Status": "Up 2 days"}
                  for _, parts in listed["groups"] for part in parts for _, name in part["containers"]}
    for name, change in (changes or {}).items():
        if change == "gone":
            del containers[name]
        elif change == "unhealthy":
            containers[name]["Health"] = {"Status": "unhealthy"}
        else:
            containers[name].update(State=change, Status="Exited (1) 5 minutes ago")
    doc = {"v": 1, "updated": panel.iso(NOW), "version": "v2026.11.5", "deployed": int(NOW) - 3 * 3600,
           "services": status.lights(listed, containers, set(env["COMPOSE_PROFILES"].split(",")), lambda path: mounted),
           "providers": status.check_providers(listed["providers"], {}, NOW, lambda url: not any(s in url for s in silent)),
           "host": {"cpu_pct": 19, "cores": 12, "temp_c": 58, "uptime_s": 4 * 86400 + 600,
                    "memory": {"total": 24 * GB, "available": 12 * GB},
                    "disks": [{"name": "Disk", "state": "ok", "total": 900 * GB, "free": 68 * GB},
                              {"name": "Backup disk", "state": "ok", "total": 1000 * GB, "free": 490 * GB}]},
           "backup": {"last": int(NOW) - 2 * 3600}}
    return panel.finish(doc, {}, NOW, ask=False)


def parts(doc):
    return {p["id"]: p for g in doc["services"] for p in g["parts"]}


# name: (the document, the Look, columns, rows)
GOLDEN = {
    "80x24-all-well": (lambda: document(), UNICODE, 80, 24),
    "80x24-a-part-down": (lambda: document({"decypharr": "exited", "vaultwarden": "unhealthy"}), UNICODE, 80, 24),
    "80x24-a-provider-down-ascii": (lambda: document(silent=("cloudflare",)), ASCII, 80, 24),
    "120x33-all-well-console": (lambda: document(), CONSOLE, 120, 33),
    "120x33-a-part-down": (lambda: document({"decypharr": "exited", "vaultwarden": "unhealthy"}), UNICODE, 120, 33),
    "120x33-a-provider-down": (lambda: document({"ntfy": "gone"}, silent=("cloudflare",)), UNICODE, 120, 33),
    "240x67-the-mount-gone": (lambda: document(mounted=False), UNICODE, 240, 67),
}


def draw(name):
    make, env, cols, rows = GOLDEN[name]
    return "\n".join(panel.frame(make(), look(env), cols, rows, NOW)) + "\n"


class UtcTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("TZ") if cls.tz is None else os.environ.update(TZ=cls.tz)
        time.tzset()


class FrameTests(UtcTests):
    def test_the_frames_are_the_ones_in_the_fixtures(self):
        for name in GOLDEN:
            with self.subTest(name):
                self.assertEqual(draw(name), (FRAMES / f"{name}.txt").read_text(),
                                 "the look changed: python3 tests/test_panel.py --write, and read the diff")

    def test_no_frame_is_wider_or_taller_than_the_screen_at_any_size(self):
        broken = document({"decypharr": "exited", "tsdproxy": "restarting"}, mounted=False, silent=("github", "tailscale"))
        for doc in (document(), broken, {"problem": "Docker isn't answering", "providers": [], "host": {}}, {}):
            for env in (UNICODE, ASCII):
                for cols in (20, 39, 40, 53, 80, 99, 100, 120, 161, 240):
                    for rows in (5, 10, 16, 24, 29, 30, 33, 50, 67):
                        lines = panel.frame(doc, look(env, color=True), cols, rows, NOW, live=True)
                        self.assertLessEqual(len(lines), rows, (cols, rows))
                        self.assertLessEqual(max(map(ui.cols, lines)), cols, (cols, rows))

    def test_at_80x24_every_part_is_on_screen_and_a_part_held_back_says_by_what(self):
        frame = draw("80x24-a-part-down")
        for part in parts(document()).values():
            self.assertIn(part["name"], frame)
        self.assertIn("✖ Downloads  stopped", frame)
        self.assertIn("▼ Player  → Downloads", frame)
        self.assertIn("✖ Downloads is down  → holds back Player, Requests, Series, Films", frame)
        self.assertIn("▲ Vault  unhealthy", frame)
        self.assertIn("9 of 23 need a look", frame)

    def test_colour_adds_nothing_but_colour(self):
        for name, (make, env, cols, rows) in GOLDEN.items():
            painted = panel.frame(make(), look(env, color=True), cols, rows, NOW)
            self.assertIn("\x1b[", "".join(painted))
            self.assertEqual("\n".join(ui.ANSI.sub("", line) for line in painted) + "\n", draw(name), name)

    def test_only_what_is_wrong_has_a_colour_of_its_own(self):
        env = {**UNICODE, "COLORTERM": "truecolor"}
        true = ui.Style(color=True, depth=2)
        shade = lambda name, lines: f"\x1b[{true.code(name)}m" in "".join(lines)
        well = document()
        well["host"]["disks"][0]["free"] = 400 * GB
        calm = panel.frame(well, look(env, color=True), 120, 33, NOW)
        self.assertEqual((shade("success", calm), shade("warning", calm), shade("destructive", calm), shade("primary", calm)), (True, False, False, False))
        self.assertEqual("".join(calm).count("\x1b[" + true.code("success") + "m●"), 8, "the name's dot and each group's")
        broken = panel.frame(document({"decypharr": "exited", "vaultwarden": "unhealthy"}), look(env, color=True), 120, 33, NOW)
        self.assertEqual((shade("warning", broken), shade("destructive", broken)), (True, True))
        held = next(line for line in broken if "Player" in line)
        self.assertIn("\x1b[2m▼\x1b[0m \x1b[2mPlayer\x1b[0m  \x1b[2mneeds Downloads\x1b[0m", held, "what only waits is dimmed, not coloured")

    def test_the_header_is_the_top_edge_of_the_hosts_box_and_what_has_no_room_goes(self):
        top = lambda cols, doc=None: panel.frame(doc or document(), look(), cols, 24, NOW)[0]
        self.assertEqual(top(80), "╭─ ● homeserver ── v2026.11.5 ── updated 3 h ago ─────── All 23 well ── 23:00 ─╮")
        self.assertEqual(top(60), "╭─ ● homeserver ── v2026.11.5 ────── All 23 well ── 23:00 ─╮")
        self.assertEqual(top(40), "╭─ ● homeserver ───────── All 23 well ─╮")
        self.assertEqual(top(40, document({"decypharr": "exited"})), "╭─ ✖ homeserver ─ 8 of 23 need a look ─╮")
        bottom = panel.frame(document(), look(), 80, 24, NOW)[3]
        self.assertTrue(bottom.endswith("─ last backup 2 h ago ── up 4 d ─╯"), bottom)

    def test_the_gauges_stand_in_columns_and_are_as_long_as_the_box_leaves(self):
        doc = document()
        doc["host"]["disks"][1]["state"] = "missing"
        lines = panel.frame(doc, look(), 80, 24, NOW)[1:3]
        self.assertEqual(lines, ["│ CPU    ━━━━───────────────  19%  58°C   Disk        ━━━━━━━━━━━━━━━━━━─  92% │",
                                 "│ Memory ━━━━━━━━━━─────────  50%         Backup disk ✖ missing                │"])
        many = document()
        many["host"]["disks"] = [{"name": f"Disk {n}", "state": "ok", "total": 10 * GB, "free": n * GB} for n in range(9)]
        for cols in (40, 80, 120):
            box = panel.frame(many, look(), cols, 33, NOW)[:4]
            self.assertEqual([ui.cols(line) for line in box], [cols] * 4, "at most two lines of them, and the box stays whole")

    def test_each_state_has_its_own_mark_in_every_set_of_characters(self):
        for tier in range(3):
            marks = [panel.MARKS[state][tier] for state in ("ok", "warn", "down", "waits", "off", "unknown")]
            self.assertEqual(len(set(marks)), len(marks), tier)

    def test_the_linux_console_gets_only_characters_its_font_has_and_ascii_only_ascii(self):
        doc = document({"decypharr": "exited", "bazarr": "unhealthy"}, silent=("github",))
        for cols, rows in ((80, 24), (120, 33)):
            console = "".join(panel.frame(doc, look(CONSOLE), cols, rows, NOW, live=True))
            self.assertEqual({c for c in console if ord(c) > 255} - CONSOLE_FONT, set())
            self.assertTrue("".join(panel.frame(doc, look(ASCII), cols, rows, NOW, live=True)).isascii())

    def test_the_chains_go_from_the_apps_to_what_they_need_outside(self):
        lines = [" → ".join(ui.ANSI.sub("", piece) for piece in line) for line in panel.dependency_lines(document(), look())]
        self.assertEqual(lines[:4], ["18 apps → Private network → Tailscale",
                                     "Requests → Player → Cloud library → Downloads → TorBox",
                                     "Downloads → Tunnel → Cloudflare",
                                     "Finances → Enable Banking"])
        self.assertIn("Daily copy → Vault", lines)
        down = [" → ".join(ui.ANSI.sub("", piece) for piece in line)
                for line in panel.dependency_lines(document({"decypharr": "exited"}), look())]
        self.assertIn("▼ Requests → ▼ Player → ▼ Cloud library → ✖ Downloads → TorBox", down, "only what isn't well has a mark")
        self.assertFalse(any("CI" in line or "GitHub" in line for line in lines), "its module is off")

    def test_a_chain_too_long_for_the_line_keeps_its_end(self):
        chain = panel.dependency_lines(document(), look())[1]
        self.assertEqual(ui.ANSI.sub("", panel.fit_chain(chain, 50, look())), "… → Player → Cloud library → Downloads → TorBox")

    def test_a_feed_that_stopped_answering_says_since_when_over_the_last_picture(self):
        frame = panel.frame(document(), look(), 80, 24, NOW, live=True, note="no news since 22:41")
        self.assertIn("no news since 22:41", frame[0])
        self.assertIn("q quit", frame[-1])
        self.assertTrue(panel.frame({"problem": "Docker isn't answering"}, look(), 80, 24, NOW)[0].endswith(
            " Docker isn't answering ── 23:00 ─╮"))


class BoardTests(unittest.TestCase):
    def board(self, env=None):
        every = {"COMPOSE_PROFILES": ",".join([*MODULES, *(e for m in MODULES.values() for e in m.get("extras", {}))]),
                 "TORBOX_API_KEY": "k", "REAL_DEBRID_API_KEY": "k", "DEBRID_MOUNT": "/srv/debrid"}
        return status.board(MODULES, every if env is None else env, BARE)

    def test_every_id_is_its_own_and_every_need_is_a_part_or_a_provider(self):
        listed = self.board()
        ids = [p["id"] for _, group in listed["groups"] for p in group] + [p["id"] for p in listed["providers"]]
        self.assertEqual(len(ids), len(set(ids)))
        names = [p["name"] for _, group in listed["groups"] for p in group] + [p["name"] for p in listed["providers"]]
        self.assertEqual(len(names), len(set(names)), "a website tells them apart by name")
        declared = {n for m in MODULES.values() for p in m.get("parts", []) for n in p.get("needs", [])}
        self.assertEqual(declared - set(ids), set())
        self.assertEqual([g for g, _ in listed["groups"]], list(status.GROUPS))

    def test_every_part_container_is_a_service_of_its_module_under_that_profile(self):
        compose = runpy.run_path(str(ROOT / "tests/test_memory_limits.py"))["services"]()
        for _, group in self.board()["groups"]:
            for part in group:
                self.assertTrue(part["containers"] or "mount" in part, part["id"])
                for profile, name in part["containers"]:
                    with self.subTest(name):
                        self.assertIn(profile, re.findall(r"[a-z0-9-]+", compose[name].get("profiles", "")) or [""])

    def test_a_provider_is_listed_while_its_key_is_set_and_a_module_that_is_on_needs_it(self):
        ids = lambda env: [p["id"] for p in self.board(env)["providers"]]
        self.assertEqual(ids({}), ["tailscale"])
        self.assertEqual(ids({"COMPOSE_PROFILES": "media,automation"}), ["tailscale", "cloudflare"])
        self.assertEqual(ids({"COMPOSE_PROFILES": "automation,finance", "REAL_DEBRID_API_KEY": "k"}),
                         ["tailscale", "real-debrid", "cloudflare", "bank"])
        downloads = next(p for _, g in self.board({"COMPOSE_PROFILES": "automation"})["groups"] for p in g if p["id"] == "downloads")
        self.assertEqual(downloads["needs"], ["tunnel", "network"], "a provider that isn't listed is no need")

    def test_local_status_toml_renames_adds_and_links(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        (root / "local").mkdir()
        (root / "local/status.toml").write_text(
            '[names]\nMedia = "Cine"\nplayer = "Tele"\ntailscale = "Red"\n[needs]\nmusic = ["nas"]\n'
            '[[parts]]\nid = "nas"\ngroup = "Storage"\nname = "NAS"\ncontainers = ["samba", "extra/minio"]\nneeds = ["power"]\n'
            '[[providers]]\nid = "power"\nname = "Power company"\n')
        listed = status.board(MODULES, {"COMPOSE_PROFILES": "media,music"}, root)
        by_id = {p["id"]: p for _, group in listed["groups"] for p in group}
        self.assertEqual([g for g, _ in listed["groups"]][0::7], ["Cine", "Storage"])
        self.assertEqual((by_id["player"]["name"], by_id["music"]["needs"]), ("Tele", ["network", "nas"]))
        self.assertEqual(by_id["nas"]["containers"], [["", "samba"], ["extra", "minio"]])
        self.assertEqual(listed["providers"], [{"id": "tailscale", "name": "Red", "check": "https://controlplane.tailscale.com/"},
                                               {"id": "power", "name": "Power company", "check": ""}])

    def test_each_mistake_in_local_status_toml_is_named_and_the_board_says_them_instead_of_a_trace(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        (root / "local").mkdir()
        self.assertEqual(status.read_own(root), ({}, []), "no file, nothing wrong")
        for text, wrong in (
                ('[[parts]]\nid = "nas"\nname = "NAS"\ncontainers = ["samba"]\n', ["[[parts]] nas has no group"]),
                ('[[parts]]\ngroup = "Storage"\nname = "NAS"\ncontainer = ["samba"]\n',
                 ["[[parts]] number 1 has keys no part has: container", "[[parts]] number 1 has no id"]),
                ('[[parts]]\nid = "nas"\ngroup = "Storage"\nname = "NAS"\ncontainers = "samba"\nneeds = [1]\nmount = 3\n',
                 ['[[parts]] nas: containers must be a list of names, like ["samba"]', "[[parts]] nas: mount must be text in quotes",
                  '[[parts]] nas: needs must be a list of ids, like ["network"]']),
                ('[[providers]]\nid = "bank"\nurl = "https://example.com"\n',
                 ["[[providers]] bank has keys no provider has: url", "[[providers]] bank has no name"]),
                ('[parts]\nid = "nas"\n', ["parts must be [[parts]] tables"]),
                ('[needs]\nplayer = "downloads"\n[names]\nplayer = 3\n',
                 ["[names] player must be a name in quotes", '[needs] player must be a list of ids, like ["network"]']),
                ('names = "TV"\n', ["names must be a [names] table"]),
                ("x = = 1\n", ["can't be read: Invalid value (at line 1, column 5)"])):
            (root / "local/status.toml").write_text(text)
            self.assertEqual(status.read_own(root)[1], wrong)
            with self.assertRaises(ValueError) as refused:
                status.board(MODULES, {}, root)
            self.assertEqual(str(refused.exception), "local/status.toml " + wrong[0] if wrong[0].startswith("can't")
                             else "local/status.toml: " + "; ".join(wrong))
        (root / "local/status.toml").write_text('[site]\nplayer = "Films"\n[[parts]]\nid = "nas"\ngroup = "Storage"\nname = "NAS"\nmount = "/mnt/nas"\n')
        self.assertEqual(status.read_own(root)[1], [], "a table another program reads is none of its business")

    def test_a_container_is_ok_warn_down_or_off_and_an_older_docker_says_health_in_words(self):
        state = lambda c, profile="media": status.container_state(c, profile, {"media"})
        self.assertEqual(state({"State": "running", "Status": "Up 2 days"}), "ok")
        self.assertEqual(state({"State": "running", "Status": "Up 2 days (healthy)"}), "ok")
        self.assertEqual(state({"State": "running", "Status": "Up 3 minutes (unhealthy)"}), "warn")
        self.assertEqual(state({"State": "running", "Status": "Up 3 seconds (health: starting)"}), "warn")
        self.assertEqual(state({"State": "running", "Status": "Up", "Health": {"Status": "unhealthy"}}), "warn")
        self.assertEqual(state({"State": "restarting", "Status": "Restarting (1) 2 seconds ago"}), "warn")
        self.assertEqual(state({"State": "exited", "Status": "Exited (0) 2 hours ago"}), "down")
        self.assertEqual((state(None), state(None, "photos"), state(None, "")), ("down", "off", "down"))

    def test_a_part_whose_key_file_is_missing_or_empty_is_down_and_holds_back_what_needs_it(self):
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder, "authkey")
            running = {"tsdproxy": {"State": "running", "Status": "Up"}, "kavita": {"State": "running", "Status": "Up (health: starting)"}}
            network = {"id": "network", "containers": [["", "tsdproxy"]], "key": str(key), "needs": []}
            reading = {"id": "reading", "containers": [["", "kavita"]], "needs": ["network"]}
            state = lambda part=network, profiles=(): status.part_state({"profile": "", **part}, running, set(profiles))
            self.assertEqual(state(), ("down", "no key yet"))
            key.write_text("")
            self.assertEqual(state(), ("down", "no key yet"))
            lit = [{"name": "All", "parts": [{"id": p["id"], "name": p["id"], "state": state(p)[0], "needs": p["needs"]} for p in (network, reading)]}]
            self.assertEqual(status.explain(lit)[0]["parts"][1]["waits"], ["network"], "starting for ever reads as waiting for the key")
            key.write_text("tskey-not-real\n")
            self.assertEqual(state(), ("ok", ""))
            listed = lambda env: next(p for _, group in status.board(MODULES, {**ENV, **env}, BARE)["groups"] for p in group if p["id"] == "network")
            self.assertEqual(listed({"APPDATA_DIR": folder})["key"], f"{folder}/tsdproxy/authkey")
            self.assertNotIn("key", listed({}), "a folder not known says nothing")
            self.assertEqual(state({**network, "containers": [["ops", "tsdproxy"]], "key": str(Path(folder, "none"))}), ("off", ""))

    def test_what_waits_is_what_needs_something_down_and_it_names_where_the_trouble_starts(self):
        well = parts(document())
        self.assertFalse(any("waits" in p for p in well.values()))
        doc = parts(document({"decypharr": "exited", "bazarr": "unhealthy", "vaultwarden": "restarting"}, mounted=False))
        self.assertEqual((doc["downloads"]["state"], doc["downloads"]["note"]), ("down", "stopped"))
        self.assertEqual((doc["library"]["state"], doc["library"]["waits"]), ("down", ["downloads"]))
        self.assertEqual(doc["player"]["waits"], ["downloads"], "the mount is down too, but it is not where it starts")
        self.assertEqual(doc["requests"]["waits"], ["downloads"])
        self.assertNotIn("waits", doc["vault-copy"], "a part that only isn't well holds nothing back")
        self.assertNotIn("waits", doc["ci"], "a part that is off waits on nothing")
        silent = parts(document(silent=("torbox", "tailscale")))
        self.assertEqual(silent["player"]["waits"], ["torbox", "tailscale"])
        self.assertEqual(silent["network"]["waits"], ["tailscale"])

    def test_needs_that_go_round_in_a_circle_end(self):
        services = [{"name": "G", "state": "ok", "parts": [
            {"id": "a", "name": "A", "state": "ok", "needs": ["b"]}, {"id": "b", "name": "B", "state": "ok", "needs": ["c"]},
            {"id": "c", "name": "C", "state": "down", "needs": ["a"]}]}]
        self.assertEqual([p.get("waits") for p in status.explain(services)[0]["parts"]], [["c"], ["c"], None])
        doc = {"services": services, "providers": []}
        self.assertTrue(panel.frame(doc, look(), 80, 24, NOW))

    def test_a_provider_is_asked_again_only_after_two_minutes_and_all_at_once(self):
        asked, cache = [], {}
        providers = [{"id": "a", "name": "A", "check": "https://a.example/"}, {"id": "b", "name": "B", "check": ""}]

        def ask(url):
            asked.append(url)
            return len(asked) < 2
        self.assertEqual(status.check_providers(providers, cache, NOW, ask),
                         [{"id": "a", "name": "A", "state": "ok"}, {"id": "b", "name": "B", "state": "unknown"}])
        self.assertEqual(status.check_providers(providers, cache, NOW + 119, ask)[0]["state"], "ok")
        self.assertEqual(len(asked), 1)
        self.assertEqual(status.check_providers(providers, cache, NOW + 120, ask)[0]["state"], "down")

    def test_an_address_answers_with_any_page_and_not_with_silence_or_a_broken_server(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(int(self.path[1:]))
                self.end_headers()

            def log_message(self, *args):
                pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join()))
        port = server.server_address[1]
        self.assertEqual([status.answers(f"http://127.0.0.1:{port}/{code}") for code in (200, 401, 404, 503)],
                         [True, True, True, False])
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        self.addCleanup(closed.close)
        self.assertFalse(status.answers(f"http://127.0.0.1:{closed.getsockname()[1]}/", timeout=1))

    def test_the_hosts_numbers_from_its_readings(self):
        with tempfile.TemporaryDirectory() as folder:
            proc, sys_ = Path(folder, "proc"), Path(folder, "sys/class/thermal")
            for zone, temp in (("thermal_zone0", "58000"), ("thermal_zone1", "63500"), ("thermal_zone2", "junk")):
                (sys_ / zone).mkdir(parents=True)
                (sys_ / zone / "temp").write_text(temp + "\n")
            proc.mkdir()
            (proc / "stat").write_text("cpu  1000 0 500 8000 500 0 0 0 0 0\ncpu0 1 2 3 4\ncpu1 1 2 3 4\nintr 5\n")
            (proc / "meminfo").write_text("MemTotal: 16000000 kB\nMemAvailable: 6240000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n")
            (proc / "uptime").write_text("172812.61 650000.10\n")
            (proc / "loadavg").write_text("2.29 2.28 2.37 3/1500 12345\n")
            backups = Path(folder, "backups")
            (backups / "restic/snapshots").mkdir(parents=True)
            os.utime(backups / "restic/snapshots", (NOW - 7200, NOW - 7200))
            env = {"APPDATA_DIR": folder, "BACKUP_DRIVE_DIR": str(backups), "BACKUP_DIR": str(Path(folder, "none"))}
            raw = status.read_host(env, str(proc), str(Path(folder, "sys")))
            numbers = status.host(raw)
            self.assertEqual({k: numbers[k] for k in ("cpu_pct", "cores", "uptime_s", "load", "temp_c")},
                             {"cpu_pct": 15, "cores": 2, "uptime_s": 172813, "load": 2.29, "temp_c": 64})
            self.assertEqual(numbers["memory"], {"total": 16000000 * 1024, "available": 6240000 * 1024})
            self.assertNotIn("swap", numbers)
            self.assertEqual(numbers["disks"][-1], {"name": "Backup disk", "state": "missing"}, "a folder, not a disk")
            self.assertEqual(status.host({"stat": "cpu  1600 0 500 8400 500 0 0 0 0 0\n"}, (10000, 8500))["cpu_pct"], 60)
            self.assertEqual(status.last_backup(env), int(NOW) - 7200)
            self.assertIsNone(status.last_backup({}))
            # On another machine the folder says nothing: Backrest's record does, and here nobody answers.
            self.assertIsNone(status.last_backup({**env, "BACKUP_REMOTE_URL": "rest:http://laptop:8000/homeserver/"}))
            # Two readings of a real disk: its free space moves between them while anything else writes.
            bare = status.host(status.read_host({}, str(Path(folder, "nowhere")), folder))
            self.assertEqual(list(bare), ["disks"])
            self.assertEqual([{k: v for k, v in disk.items() if k != "free"} for disk in bare["disks"]],
                             [{k: v for k, v in disk.items() if k != "free"} for disk in numbers["disks"][:1]])


class CommandTests(UtcTests):
    def run_cli(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with unittest.mock.patch.dict(os.environ, env or {}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hs["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def feed(self, doc):
        path = Path(tempfile.mkdtemp()) / "feed.json"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(json.dumps(doc))
        return str(path)

    def test_json_is_one_object_with_the_board_the_providers_and_the_host(self):
        docker = lambda path: [{"Names": ["/tsdproxy"], "State": "running", "Status": "Up"},
                               {"Names": ["/monitoring-docker-proxy"], "State": "running", "Status": "Up"}]
        with unittest.mock.patch.object(status, "docker_get", lambda: docker):
            code, out, _ = self.run_cli("--json", "panel", "--offline")
        doc = json.loads(out)
        self.assertEqual((code, doc["v"]), (0, 1))
        self.assertLessEqual({"updated", "version", "deployed", "services", "providers", "host", "backup"}, set(doc))
        self.assertEqual(doc["services"][-1]["parts"][0], {"id": "network", "name": doc["services"][-1]["parts"][0]["name"],
                                                           "state": "ok", "needs": ["tailscale"]})
        self.assertEqual({(p["id"], p["state"]) for p in doc["providers"]} & {("tailscale", "unknown")}, {("tailscale", "unknown")})
        self.assertIn("check", doc["providers"][0], "the panel that reads this asks the providers itself")

    def test_without_docker_the_document_says_so_and_the_frame_too(self):
        def refuses():
            def get(path):
                raise ConnectionRefusedError("no docker here")
            return get
        with unittest.mock.patch.object(status, "docker_get", refuses):
            code, out, _ = self.run_cli("--json", "panel", "--offline")
            frame = self.run_cli("panel", "--once", "--offline", env={"COLUMNS": "80", "LINES": "24"})[1]
        self.assertEqual((code, json.loads(out)["problem"]), (0, "Docker isn't answering"))
        self.assertNotIn("services", json.loads(out))
        self.assertIn("Docker isn't answering", frame.splitlines()[0])

    def test_once_draws_one_frame_of_the_feed_it_is_given_at_the_terminals_size(self):
        path = self.feed(document({"decypharr": "exited", "vaultwarden": "unhealthy"}))
        for name in ("80x24-a-part-down", "120x33-a-part-down"):
            cols, rows = GOLDEN[name][2:]
            env = {**UNICODE, "COLUMNS": str(cols), "LINES": str(rows), "NO_COLOR": "1"}
            with unittest.mock.patch.object(time, "time", lambda: NOW):
                code, out, _ = self.run_cli("panel", "--once", "--offline", "--feed", path, env=env)
            self.assertEqual((code, out), (0, (FRAMES / f"{name}.txt").read_text()))

    def test_a_feed_that_is_not_there_is_an_error_not_a_trace(self):
        code, out, _ = self.run_cli("--json", "panel", "--feed", "/nonexistent/feed.sock")
        self.assertEqual((code, json.loads(out)["ok"]), (1, False))

    def test_a_feed_that_is_json_of_another_shape_is_an_error_not_a_trace(self):
        good = json.loads(json.dumps(document()))
        for doc, what in (([], "it is no object"), (None, "it is no object"), ({**good, "services": {"a": 1}}, "the services of the document"),
                          ({**good, "services": [{"name": "G", "parts": [{"id": "a", "name": "A"}]}]}, "a part of G has no state"),
                          ({**good, "host": {"cpu_pct": "high"}}, "the cpu_pct of the host is 'high'"),
                          ({**good, "host": {"disks": [{"name": "Disk", "state": "ok", "total": 0, "free": 0}]}}, "the total of the disk Disk is 0")):
            code, out, _ = self.run_cli("--json", "panel", "--once", "--feed", self.feed(doc))
            self.assertEqual(code, 1)
            self.assertIn(f"doesn't answer: what it gives is no status document: {what}", json.loads(out)["error"])

    def test_whatever_a_feed_holds_it_is_refused_or_it_draws(self):
        good = json.loads(json.dumps(document({"decypharr": "exited"}, silent=("cloudflare",))))
        wrong = [None, [], {}, "x", "", 0, -1, 2.5, 1e30, -1e30, True, float("nan"), [1], ["x"], [{}], {"a": 1}]

        def places(node, here=()):
            yield here
            for key, value in (node.items() if isinstance(node, dict) else enumerate(node[:1]) if isinstance(node, list) else ()):
                yield from places(value, (*here, key))

        def changed(place, change):
            doc = json.loads(json.dumps(good))
            *way, last = place
            node = doc
            for key in way:
                node = node[key]
            change(node, last)
            return doc

        refused = drawn = 0
        for place in list(places(good))[1:]:
            for doc in [changed(place, lambda node, key: node.pop(key) if isinstance(node, dict) else None),
                        *(changed(place, lambda node, key, value=value: node.__setitem__(key, value)) for value in wrong)]:
                try:
                    panel.document(doc)
                except ValueError:
                    refused += 1
                    continue
                shown = panel.finish(doc, {}, NOW, ask=False)
                for env, cols, rows in ((UNICODE, 80, 24), (ASCII, 60, 20), (UNICODE, 120, 33), (CONSOLE, 240, 67)):
                    panel.frame(shown, look(env), cols, rows, NOW, live=True)
                drawn += 1
        self.assertGreater(refused, 200)
        self.assertGreater(drawn, 50, "a key the document may leave out, and a value of the right kind, are no reason to refuse it")

    def test_the_live_screen_keeps_the_last_picture_when_the_feed_turns_into_another_shape(self):
        path = self.feed(document({"decypharr": "exited"}))
        asked = []

        def source():
            asked.append(1)
            if len(asked) == 2:
                Path(path).write_text("[]")
            elif len(asked) == 3:
                raise KeyboardInterrupt
            return panel.read_feed(path)
        out = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"COLUMNS": "80", "LINES": "24"}), \
                unittest.mock.patch.object(sys, "stdin", io.StringIO()):
            panel.run(source, look(), 0, out=out, here=False)
        first, second = out.getvalue().split("\x1b[?2026h")[1:]
        self.assertIn("Downloads is down", first)
        self.assertIn("no news since", second)
        self.assertNotIn("\x1b[2J", second.split("\x1b[?2026l")[0], "the rest of the picture stays as it was")

    def test_a_feed_whose_producer_failed_shows_why_as_the_problem(self):
        why = "local/status.toml can't be read: Invalid value (at line 40, column 5)"
        path = self.feed({"ok": False, "error": why})
        self.assertEqual(panel.read_feed(path), {"problem": why})
        env = {**UNICODE, "LINES": "24"}
        wide = self.run_cli("panel", "--once", "--feed", path, env={**env, "COLUMNS": "120"})[1].splitlines()
        self.assertIn("✖ homeserver ─", wide[0])
        self.assertIn(why, wide[0])
        self.assertEqual(len(wide), 2, "said once, in the top edge")
        narrow = self.run_cli("panel", "--once", "--feed", path, env={**env, "COLUMNS": "44"})[1].splitlines()
        self.assertEqual([ui.cols(line) for line in narrow], [44] * 4)
        self.assertEqual(" ".join(line.strip("│ ") for line in narrow[1:3]), why, "with no room there, in full under it")
        self.assertNotIn("Nothing is on yet", "".join(wide + narrow))
        painted = panel.frame(panel.read_feed(path), look(color=True), 44, 24, NOW)
        self.assertIn(look(color=True).mark("down"), painted[0])
        self.assertIn(look(color=True).paint("value (at line 40, column 5)", "down"), painted[2])

    def test_the_reason_a_feed_never_answered_is_on_screen_under_since_when(self):
        frame = panel.frame({"problem": "The status feed doesn't answer (it isn't there)"}, look(), 80, 24, NOW, live=True, note="no news since 22:41")
        self.assertIn("no news since 22:41", frame[0])
        self.assertIn("The status feed doesn't answer (it isn't there)", frame[1])

    def test_an_error_names_the_feed_only_when_one_was_asked_for(self):
        def broken(*_):
            raise ValueError("local/status.toml can't be read")
        with unittest.mock.patch.object(status, "board", broken):
            code, out, _ = self.run_cli("--json", "panel", "--offline")
        self.assertEqual((code, json.loads(out)), (1, {"ok": False, "error": "local/status.toml can't be read"}))
        code, out, _ = self.run_cli("--json", "panel", "--feed", "/nonexistent/feed.sock")
        self.assertIn("the status feed at /nonexistent/feed.sock doesn't answer: ", json.loads(out)["error"])

    def test_the_feed_can_be_a_socket_that_answers_with_the_document(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        server = socket.socket(socket.AF_UNIX)
        server.bind(str(folder / "feed.sock"))
        server.listen(1)
        self.addCleanup(server.close)

        def answer():
            connection, _ = server.accept()
            connection.sendall(json.dumps(document()).encode())
            connection.close()
        thread = threading.Thread(target=answer)
        thread.start()
        self.assertEqual(panel.read_feed(str(folder / "feed.sock"))["version"], "v2026.11.5")
        thread.join()

    def test_a_module_toml_with_a_misspelt_part_key_is_named_by_doctor(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        (root / "stacks/core").mkdir(parents=True)
        (root / "compose.yaml").write_text("include:\n  - stacks/core/compose.yaml\n")
        (root / "stacks/core/module.toml").write_text('title = "Core"\nsummary = "s"\nalways = true\n')
        (root / "local/stacks/mine").mkdir(parents=True)
        (root / "local/stacks/mine/compose.yaml").write_text("services: {}\n")
        (root / "local/stacks/mine/module.toml").write_text(
            'title = "Mine"\nsummary = "s"\n[[parts]]\nid = "mine"\ngroup = "Mine"\nname = "Mine"\ncontainer = ["mine"]\n')
        (root / ".env").write_text("")
        found = hs["check"](hs["load_modules"](root), {"X": "1"}, root / ".env", root, docker=False)
        self.assertIn("local/stacks/mine/module.toml has keys no module has: [[parts]] container", [p["message"] for p in found])

    def test_a_mistake_in_local_status_toml_is_a_doctor_warning_and_the_panels_error(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        (root / "stacks/core").mkdir(parents=True)
        (root / "compose.yaml").write_text("include:\n  - stacks/core/compose.yaml\n")
        (root / "stacks/core/module.toml").write_text('title = "Core"\nsummary = "s"\nalways = true\n')
        (root / "local").mkdir()
        (root / ".env").write_text("")
        about = lambda: [(p["level"], p["message"]) for p in hs["check"](hs["load_modules"](root), {"X": "1"}, root / ".env", root, docker=False)
                         if "status.toml" in p["message"]]
        self.assertEqual(about(), [], "no file")
        (root / "local/status.toml").write_text('[needs]\nplayer = "downloads"\n[[parts]]\nid = "nas"\nname = "NAS"\n')
        self.assertEqual(about(), [("warn", "local/status.toml: [[parts]] nas has no group"),
                                   ("warn", 'local/status.toml: [needs] player must be a list of ids, like ["network"]')])
        (root / "local/status.toml").write_text("x = = 1\n")
        self.assertEqual(about(), [("warn", "local/status.toml can't be read: Invalid value (at line 1, column 5)")])
        with unittest.mock.patch.object(panel, "collect", lambda modules, env, _, state, now: collect(modules, env, root, state, now)):
            code, out, _ = self.run_cli("--json", "panel", "--offline")
        self.assertEqual((code, json.loads(out)), (1, {"ok": False, "error": "local/status.toml can't be read: Invalid value (at line 1, column 5)"}))


class ScreenTests(unittest.TestCase):
    """The live screen, on a real terminal (a pty): it draws again by itself, follows the window and leaves it clean."""

    def start(self, feed, cols=80, rows=24, env=UNICODE, every=1):
        pid, fd = pty.fork()
        if pid == 0:
            try:
                os.environ.update(env, TZ="UTC")
                time.tzset()
                fcntl.ioctl(1, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                # Not this machine's lid: on a laptop with its lid shut the console panel rests and draws nothing.
                panel.lid_closed = lambda: None
                # A stream of its own: the test runner's may hold text another test printed.
                panel.run(lambda: panel.read_feed(feed), look(env), every, out=open(1, "w", closefd=False))
            finally:
                os._exit(0)
        self.addCleanup(lambda: (os.close(fd), self.reap(pid)))
        self.unread, self.screen = b"", {}
        return pid, fd

    def reap(self, pid):
        try:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass

    def read_until(self, fd, text, seconds=15):
        """What the terminal got, up to and with text. What came after it waits for the next call, so a
        step never takes an earlier step's bytes for its own."""
        mark, end = text.encode(), time.time() + seconds
        while mark not in self.unread:
            if not select.select([fd], [], [], max(0, end - time.time()))[0]:
                self.fail(f"{text!r} never came; the terminal got {self.unread[-600:]!r}")
            try:
                self.unread += os.read(fd, 65536)
            except OSError:
                self.fail(f"the panel left before {text!r}; the terminal got {self.unread[-600:]!r}")
        got, _, self.unread = self.unread.partition(mark)
        return (got + mark).decode()

    def next_frame(self, fd, holding="", seconds=15):
        """The next frame the panel sent, whole (the first that has holding in it), drawn onto self.screen:
        {row: its text}, what a person sees after it."""
        end = time.time() + seconds
        while True:
            sent = self.read_until(fd, "\x1b[?2026l", max(0, end - time.time()))
            for clear, row, line in re.findall(r"(\x1b\[2J)|\x1b\[(\d+);1H([^\x1b]*)", sent):
                if clear:
                    self.screen.clear()
                else:
                    self.screen[int(row)] = line
            if holding in sent:
                return sent

    def on_screen(self):
        return "\n".join(self.screen[row] for row in sorted(self.screen))

    def feed(self, doc):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        (folder / "feed.json").write_text(json.dumps(doc))
        return folder / "feed.json"

    def test_it_draws_refreshes_by_itself_and_q_leaves_the_terminal_clean(self):
        feed = self.feed(document())
        pid, fd = self.start(str(feed))
        first = self.next_frame(fd)
        self.assertIn("\x1b[?1049h\x1b[?25l\x1b[2J", first[:40], "its own screen, no cursor")
        self.assertIn("All 23 well", self.screen[1])
        self.assertIn("q quit", self.screen[24])
        feed.with_name("next.json").write_text(json.dumps(document({"decypharr": "exited"})))
        feed.with_name("next.json").replace(feed)
        second = self.next_frame(fd, "Downloads is down")
        self.assertNotIn("\x1b[2J", second, "a refresh clears nothing: only the lines that changed are drawn")
        self.assertNotIn("Monitoring", second, "a line that didn't change isn't drawn again")
        self.assertIn("Monitoring", self.on_screen())
        os.write(fd, b"q")
        rest = self.read_until(fd, "\x1b[?1049l")
        self.assertIn("\x1b[?25h", rest)
        self.assertEqual(os.waitpid(pid, 0)[1], 0)

    def test_it_follows_the_window_at_once(self):
        pid, fd = self.start(str(self.feed(document({"decypharr": "exited"}))), every=3600)  # so that only the new size draws again
        self.next_frame(fd)
        self.assertNotIn("╭─ ✖ Media ", self.on_screen(), "at 80x24 the groups have no boxes")
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 33, 120, 0, 0))
        self.assertIn("\x1b[2J", self.next_frame(fd), "what the old size left is cleared")
        self.assertIn("╭─ ✖ Media ", self.on_screen())
        self.assertEqual(ui.cols(self.screen[1]), 120)

    def test_a_feed_that_goes_away_leaves_the_last_picture_and_says_since_when(self):
        feed = self.feed(document({"decypharr": "exited"}))
        pid, fd = self.start(str(feed))
        self.next_frame(fd)
        # Every line but the ones that follow the clock and this machine's CPU.
        picture = lambda: [line for line in self.on_screen().splitlines()[1:] if "%" not in line and " ago " not in line]
        before = picture()
        self.assertIn("Downloads is down", "\n".join(before))
        self.assertGreater(len(before), 18)
        feed.unlink()
        self.next_frame(fd, "no news since")
        self.assertIn("no news since", self.screen[1])
        self.assertEqual(picture(), before, "the last picture stays")

    def test_ctrl_c_and_a_stop_from_systemd_leave_it_clean_too(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        (folder / "feed.json").write_text(json.dumps(document()))
        for stop in (lambda pid, fd: os.write(fd, b"\x03"), lambda pid, fd: os.kill(pid, 15)):
            pid, fd = self.start(str(folder / "feed.json"))
            self.read_until(fd, "q quit")
            stop(pid, fd)
            self.assertIn("\x1b[?25h", self.read_until(fd, "\x1b[?1049l"))
            self.assertEqual(os.waitpid(pid, 0)[1], 0)

    def test_the_linux_console_takes_the_looks_colours_and_gets_its_own_back(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        (folder / "feed.json").write_text(json.dumps(document()))
        pid, fd = self.start(str(folder / "feed.json"), env=CONSOLE)
        first = self.read_until(fd, "q quit")
        self.assertIn("\x1b]P26dc88f\x1b\\\x1b]PA6dc88f\x1b\\", first, "green and bright green are the palette's success")
        self.assertIn("\x1b]P474a7e8\x1b\\\x1b]PC74a7e8\x1b\\", first, "blue and bright blue are its primary")
        os.write(fd, b"q")
        self.assertIn("\x1b]R\x1b\\", self.read_until(fd, "\x1b[?1049l"))
        os.waitpid(pid, 0)
        pid, fd = self.start(str(folder / "feed.json"))
        self.assertNotIn("\x1b]", self.read_until(fd, "q quit"), "another terminal keeps its colours")

    def test_only_the_lines_that_changed_are_sent(self):
        out = io.StringIO()
        panel.paint_frame(out, ["one", "two", "three"], [], 10)
        self.assertEqual(out.getvalue().count("\x1b[K"), 3)
        out = io.StringIO()
        panel.paint_frame(out, ["one", "2", "three"], ["one", "two", "three", "four"], 10)
        self.assertEqual(out.getvalue(), "\x1b[?2026h\x1b[2;1H2\x1b[0m\x1b[K\x1b[4;1H\x1b[K\x1b[?2026l")
        out = io.StringIO()
        panel.paint_frame(out, ["one"], ["one"], 10)
        self.assertEqual(out.getvalue(), "")

    def test_a_line_as_wide_as_the_screen_keeps_its_last_character(self):
        out = io.StringIO()
        panel.paint_frame(out, ["│ full │", "short"], [], 8)
        self.assertEqual(out.getvalue(), "\x1b[?2026h\x1b[1;1H│ full │\x1b[0m\x1b[2;1Hshort\x1b[0m\x1b[K\x1b[?2026l",
                         "erasing to the end of the line there would erase the frame's right edge")

    def test_the_lid_and_the_consoles_own_blanking_time_are_read_where_the_kernel_says_them(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(panel.lid_closed(folder), "a machine without a lid")
            (Path(folder) / "LID0").mkdir()
            (Path(folder) / "LID0/state").write_text("state:      closed\n")
            self.assertTrue(panel.lid_closed(folder))
            (Path(folder) / "LID0/state").write_text("state:      open\n")
            self.assertFalse(panel.lid_closed(folder))
            (Path(folder) / "blank").write_text("60\n")
            self.assertEqual(panel.console_blank(str(Path(folder) / "blank")), 1)
            (Path(folder) / "blank").write_text("0\n")
            self.assertEqual(panel.console_blank(str(Path(folder) / "blank")), 0)
            self.assertIsNone(panel.console_blank(str(Path(folder) / "none")))


class HostStepTests(unittest.TestCase):
    """bootstrap-host.sh's step for the first console, run with systemctl and tty replaced."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        for folder in ("units", "fonts", "repo"):
            (self.root / folder).mkdir()
        (self.root / "fonts/Lat15-TerminusBold32x16.psf.gz").write_text("")
        (self.root / "fonts/Lat15-Fixed16.psf.gz").write_text("")

    def step(self, env_text, tty="/dev/pts/3"):
        """(what it said, the systemctl calls, {unit file: text}) after the step ran against this .env."""
        (self.root / "repo/.env").write_text(env_text)
        script = (HELPERS + 'step() { :; }\nsystemctl() { echo "$*" >> "$root/calls"; }\ntty() { echo "$TTY"; }\n'
                  + PANEL_STEP.replace("/etc/systemd/system", "$root/units").replace("/usr/share/consolefonts", "$root/fonts"))
        (self.root / "calls").write_text("")
        r = subprocess.run(["bash", "-euc", script], capture_output=True, text=True, cwd=self.root, check=True,
                           env={**os.environ, "root": str(self.root), "repo": str(self.root / "repo"), "owner": "ana", "TTY": tty})
        return (r.stdout.strip(), (self.root / "calls").read_text().splitlines(),
                {p.name: p.read_text() for p in (self.root / "units").iterdir()})

    def test_without_the_key_it_installs_nothing_and_says_how_to_turn_it_on(self):
        for env_text in ("", "PANEL_SCREEN=\n", "PANEL_SCREEN=no\n"):
            said, calls, units = self.step(env_text)
            self.assertEqual((calls, units), ([], {}))
            self.assertIn("./homeserver env set PANEL_SCREEN yes", said)

    def test_with_the_key_the_panel_runs_on_tty1_as_a_user_of_its_own_and_the_feed_as_the_owner(self):
        said, calls, units = self.step("PANEL_SCREEN=yes\n")
        repo = self.root / "repo"
        self.assertEqual(sorted(units), ["homeserver-panel-feed.socket", "homeserver-panel-feed@.service", "homeserver-panel.service"])
        service = units["homeserver-panel.service"]
        for line in ("DynamicUser=yes", "TTYPath=/dev/tty1", "Conflicts=getty@tty1.service", "ProtectHome=tmpfs", "NoNewPrivileges=yes",
                     f'ExecStart=/usr/bin/python3 "{repo}/homeserver" panel --feed /run/homeserver-panel/feed.sock --blank 5',
                     f'BindReadOnlyPaths="{repo}/homeserver" "{repo}/cli" "{repo}/compose.yaml" "{repo}/stacks"',
                     "ExecStartPre=-+/usr/bin/setfont -C /dev/tty1 Lat15-TerminusBold32x16"):
            self.assertIn(line + "\n", service)
        self.assertNotRegex(service, r"(?m)^User=|\.env|docker")
        feed = units["homeserver-panel-feed@.service"]
        self.assertIn(f'User=ana\nWorkingDirectory={repo}\nExecStart="{repo}/homeserver" --json panel --offline\n', feed)
        self.assertIn("ListenStream=/run/homeserver-panel/feed.sock\n", units["homeserver-panel-feed.socket"])
        self.assertEqual(calls, ["daemon-reload", "enable --now homeserver-panel-feed.socket", "enable homeserver-panel.service",
                                 "restart homeserver-panel.service"])
        self.assertIn("Alt+F2", said)

    def test_run_from_the_first_console_it_waits_for_the_next_boot(self):
        said, calls, _ = self.step("PANEL_SCREEN=yes\n", tty="/dev/tty1")
        self.assertNotIn("restart homeserver-panel.service", calls)
        self.assertIn("next boot", said)

    def test_emptying_the_key_takes_it_all_away_and_gives_the_login_prompt_back(self):
        self.step("PANEL_SCREEN=yes\n")
        said, calls, units = self.step("PANEL_SCREEN=\n")
        self.assertEqual(units, {})
        self.assertEqual(calls, ["disable --now homeserver-panel.service homeserver-panel-feed.socket", "daemon-reload",
                                 "start getty@tty1.service"])
        self.assertEqual(self.step("PANEL_SCREEN=\n")[1], [], "and again: nothing left to do")

    def test_the_blanking_time_and_the_font_are_taken_only_when_they_are_a_number_and_a_file_name(self):
        _, _, units = self.step("PANEL_SCREEN=on\nPANEL_BLANK=12\nPANEL_FONT=Lat15-Fixed16\n")
        self.assertIn("--blank 12\n", units["homeserver-panel.service"])
        self.assertIn("setfont -C /dev/tty1 Lat15-Fixed16\n", units["homeserver-panel.service"])
        self.assertNotIn("setfont", self.step("PANEL_SCREEN=1\nPANEL_FONT=none\n")[2]["homeserver-panel.service"])
        self.assertNotIn("setfont", self.step("PANEL_SCREEN=1\nPANEL_FONT=NoSuchFont\n")[2]["homeserver-panel.service"])
        for value in ("5; touch pwned", "$(touch pwned)", "x --every 0", "../../etc/passwd"):
            _, _, units = self.step(f"PANEL_SCREEN=yes\nPANEL_BLANK={value}\nPANEL_FONT={value}\n")
            self.assertIn("--blank 5\n", units["homeserver-panel.service"], value)
            self.assertNotIn("pwned", "".join(units.values()) + " ".join(p.name for p in self.root.rglob("*")), value)

    def test_it_leaves_the_lid_sleep_battery_and_the_consoles_own_blanking_alone(self):
        for word in ("logind", "HandleLid", "sleep.target", "suspend", "consoleblank", "grub", "charge_control", "setterm"):
            self.assertNotIn(word, PANEL_STEP)


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        os.environ["TZ"] = "UTC"
        time.tzset()
        FRAMES.mkdir(parents=True, exist_ok=True)
        for name in GOLDEN:
            (FRAMES / f"{name}.txt").write_text(draw(name))
            print(f"wrote tests/fixtures/panel/{name}.txt")
    else:
        unittest.main()
