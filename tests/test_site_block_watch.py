"""What scripts/site-block-watch.py tells the phone about a block of a site's addresses, how its fetch
reaches a Cloudflare host through WARP when a block cuts the direct way, and that it and
scripts/site-deploy-watch.py do nothing on a server that hasn't set them up."""
import contextlib
import io
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
script = runpy.run_path(str(ROOT / "scripts/site-block-watch.py"))
step, observe, fetch = script["step"], script["observe"], script["fetch"]
WORDS = script["wording"]({"SITE_BLOCK_COUNTRY": "Spain", "SITE_BLOCK_NETWORKS": "Spanish networks",
                           "SITE_BLOCK_KIND": "match-day block"})
# Runs a script with every way out closed: opening a socket, resolving a name or starting a program
# fails and leaves a mark.
GUARD = """
import os, runpy, socket, subprocess, sys
def refuse(*args, **kwargs):
    open(os.environ["GUARD_MARK"], "a").close()
    raise OSError("this test allows no network and no programs")
socket.socket.connect = socket.create_connection = socket.getaddrinfo = subprocess.Popen.__init__ = refuse
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
NOW = datetime(2026, 11, 21, 19, 5, tzinfo=timezone.utc).timestamp()  # 7:05 pm in the tests' UTC
RUN = 5 * 60
A, B = "104.0.0.1", "172.0.0.2"


def setUpModule():
    global saved_tz
    saved_tz = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()


def tearDownModule():
    os.environ.pop("TZ") if saved_tz is None else os.environ.update(TZ=saved_tz)
    time.tzset()


def seen(site=("ok", "ok"), media=("ok", "ok")):
    return {"example.com": dict(zip((A, B), site)), "media.example.com": dict(zip((A, B), media))}


class ObserveTests(unittest.TestCase):
    def test_direct_failure_is_blocked_when_warp_answers_and_down_when_it_doesnt(self):
        direct_ok, warp_ok = {"a.example": {A}}, {"a.example": {B}}

        def reach(host, ip, proxy=None, path="/"):
            return ip in (warp_ok if proxy else direct_ok).get(host, set())
        resolve = {"a.example": [A, B, "10.0.0.3"], "gone.example": []}.get
        self.assertEqual(observe({"a.example": "/", "gone.example": "/"}, ("172.18.0.15", 1080), resolve, reach),
                         {"a.example": {A: "ok", B: "blocked", "10.0.0.3": "down"}})
        self.assertEqual(observe({"a.example": "/"}, None, resolve, reach),
                         {"a.example": {A: "ok", B: "down", "10.0.0.3": "down"}})

    def test_an_entry_with_a_path_is_asked_for_it_and_stays_keyed_by_its_host(self):
        hosts = script["targets"]("example.com, media.example.com/robots.txt,,status.example.com/a/status.json")
        self.assertEqual(hosts, {"example.com": "/", "media.example.com": "/robots.txt",
                                 "status.example.com": "/a/status.json"})
        asked = []

        def reach(host, ip, proxy=None, path="/"):
            asked.append((host, bool(proxy), path))
            return bool(proxy)
        self.assertEqual(observe(hosts, ("172.18.0.15", 1080), lambda host: [A], reach),
                         {host: {A: "blocked"} for host in hosts})
        self.assertEqual(asked, [(host, way, path) for host, path in hosts.items() for way in (False, True)])

    def test_the_request_asks_for_the_path_and_any_answer_is_reachable(self):
        tls = unittest.mock.MagicMock()
        tls.__enter__.return_value.recv.return_value = b"HTTP/1.1 404 Not F"
        context = unittest.mock.Mock(**{"wrap_socket.return_value": tls})
        with unittest.mock.patch("socket.create_connection") as connect, \
                unittest.mock.patch("ssl.create_default_context", return_value=context):
            self.assertTrue(script["reach"]("media.example.com", A, path="/robots.txt"))
            self.assertTrue(script["reach"]("example.com", A))
        self.assertEqual([c.args[0] for c in connect.call_args_list], [(A, 443), (A, 443)])
        self.assertEqual([c.kwargs["server_hostname"] for c in context.wrap_socket.call_args_list],
                         ["media.example.com", "example.com"])
        sent = [c.args[0].decode() for c in tls.__enter__.return_value.sendall.call_args_list]
        self.assertTrue(sent[0].startswith("HEAD /robots.txt HTTP/1.1\r\nHost: media.example.com\r\n"), sent[0])
        self.assertTrue(sent[1].startswith("HEAD / HTTP/1.1\r\nHost: example.com\r\n"), sent[1])


class CloudflareStatusTests(unittest.TestCase):
    addresses = {
        "github.com": ["20.0.0.1"],
        "indexers.prowlarr.com": ["188.114.96.5"],
        "example.com": [A, B],
        "1.1.1.1": ["1.1.1.1"],
        "torrentio.strem.fun": ["188.114.96.5"],
        "api.torbox.app": ["104.20.28.56"],
    }

    def status(self, direct_fails=(), warp_fails=()):
        def reach(host, ip, proxy=None, timeout=3):
            return (host, ip) not in (warp_fails if proxy else direct_fails)

        proxy = unittest.mock.Mock(return_value=("172.18.0.15", 1080))
        result = script["cloudflare_status"](resolve=self.addresses.get, reach=reach,
                                             get_proxy=proxy, loss=lambda: "0%")
        return result, proxy

    def test_no_block_when_direct_probes_work(self):
        (state, message), proxy = self.status()
        self.assertEqual((state, message), ("no_block", "No Cloudflare block detected."))
        proxy.assert_not_called()

    def test_block_when_the_same_addresses_answer_through_warp(self):
        (state, message), _ = self.status(direct_fails={("example.com", A), ("1.1.1.1", "1.1.1.1")})
        self.assertEqual(state, "blocked")
        self.assertIn("Cloudflare block active", message)
        self.assertIn("WARP OK (loss 0%)", message)
        self.assertIn("Torrentio and TorBox reachable through WARP", message)
        self.assertIn("Prowlarr's definition-update error", message)

    def test_warp_failure_during_a_suspected_block_is_a_problem(self):
        (state, message), _ = self.status(
            direct_fails={("example.com", A), ("1.1.1.1", "1.1.1.1")},
            warp_fails={(host, ip) for host, ips in self.addresses.items() for ip in ips},
        )
        self.assertEqual(state, "warp_down")
        self.assertIn("Cloudflare block suspected", message)
        self.assertIn("WARP is not answering", message)

    def test_working_alternate_addresses_do_not_confirm_a_block(self):
        unavailable = {("example.com", A), ("1.1.1.1", "1.1.1.1")}
        (state, _), _ = self.status(direct_fails=unavailable, warp_fails=unavailable)
        self.assertEqual(state, "inconclusive")

    def test_working_warp_does_not_imply_both_apps_are_covered(self):
        (state, message), _ = self.status(
            direct_fails={("example.com", A), ("1.1.1.1", "1.1.1.1")},
            warp_fails={("api.torbox.app", "104.20.28.56")},
        )
        self.assertEqual(state, "warp_degraded")
        self.assertIn("TorBox did not answer through WARP", message)


class StepTests(unittest.TestCase):
    def setUp(self):
        self.state, self.now, self.sent, self.windows = {}, NOW, [], []

    def run_step(self, observation, runs=1):
        for _ in range(runs):
            messages, ended = step(self.state, observation, self.now, WORDS)
            self.sent += messages
            self.windows += [ended] if ended else []
            self.now += RUN

    def test_full_block_alerts_once_on_problems_and_its_end_replaces_it(self):
        self.run_step(seen(site=("blocked", "blocked")), runs=6)
        self.assertEqual(len(self.sent), 1)
        start = self.sent[0]
        self.assertEqual((start["title"], start["group"], start["priority"]),
                         ("Visitors in Spain can't open example.com", "problems", 3))
        self.assertEqual(start["message"], "Since 7:05 pm, Spanish networks block its Cloudflare addresses:\n"
                         "- example.com: 2 of 2 addresses\n"
                         "Through WARP it answers, so the site is fine: it's a match-day block. "
                         "You'll hear when it ends.")
        self.run_step(seen(), runs=4)
        self.assertEqual(len(self.sent), 2)
        end = self.sent[1]
        self.assertEqual((end["title"], end["group"], end["priority"], end["sequence_id"]),
                         ("Spain can open example.com again", "problems", 2, start["sequence_id"]))
        self.assertEqual(end["message"], "The block lasted 30 min, 7:05 pm to 7:35 pm.")
        self.assertEqual(self.windows, [{"start": NOW, "end": NOW + 6 * RUN, "worst": "full",
                                         "blocked": [f"example.com {A}", f"example.com {B}"]}])

    def test_partial_block_is_a_quiet_server_log_message(self):
        self.run_step(seen(site=("blocked", "ok"), media=("blocked", "ok")), runs=2)
        self.run_step(seen(), runs=3)
        start, end = self.sent
        self.assertEqual((start["title"], start["group"], start["priority"]),
                         ("example.com and media.example.com partly blocked in Spain", "log", 2))
        self.assertIn("- media.example.com: 1 of 2 addresses", start["message"])
        self.assertEqual((end["group"], self.windows[0]["worst"]), ("log", "partial"))

    def test_partial_growing_to_full_is_told_once_more_then_nothing_until_it_ends(self):
        self.run_step(seen(site=("blocked", "ok")), runs=2)
        self.run_step(seen(site=("blocked", "blocked")), runs=3)
        self.run_step(seen(site=("blocked", "ok")), runs=3)
        self.assertEqual([(m["group"], m["title"]) for m in self.sent],
                         [("log", "example.com partly blocked in Spain"),
                          ("problems", "Visitors in Spain can't open example.com")])
        self.run_step(seen(), runs=3)
        self.assertEqual(self.sent[-1]["group"], "problems")

    def test_one_blocked_run_is_a_blip_and_says_nothing(self):
        self.run_step(seen(site=("blocked", "blocked")))
        self.run_step(seen(), runs=3)
        self.run_step(seen(site=("blocked", "blocked")))
        self.assertEqual((self.sent, self.windows), ([], []))

    def test_a_block_that_flickers_off_for_less_than_settle_stays_one_window(self):
        self.run_step(seen(site=("blocked", "blocked")), runs=2)
        self.run_step(seen(), runs=2)
        self.run_step(seen(site=("blocked", "blocked")), runs=2)
        self.run_step(seen(), runs=3)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[1]["message"], "The block lasted 30 min, 7:05 pm to 7:35 pm.")

    def test_down_both_ways_is_left_to_the_other_watchers(self):
        self.run_step(seen(site=("down", "down"), media=("down", "down")), runs=6)
        self.run_step(seen(site=("down", "down")), runs=6)
        self.assertEqual((self.sent, self.state), ([], {}))

    def test_a_run_that_reaches_nothing_neither_ends_nor_starts_a_block(self):
        self.run_step(seen(site=("blocked", "blocked")), runs=2)
        self.run_step(seen(site=("down", "down"), media=("down", "down")), runs=6)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("open", self.state)

    def test_without_a_country_the_messages_say_here(self):
        now, sent = NOW, []
        for observation in [seen(site=("blocked", "ok"))] * 2 + [seen(site=("blocked", "blocked"))] + [seen()] * 3:
            sent += step(self.state, observation, now)[0]
            now += RUN
        self.assertEqual([m["title"] for m in sent], ["example.com partly blocked here",
                                                      "Visitors here can't open example.com",
                                                      "Visitors here can open example.com again"])
        self.assertIn("networks here block its Cloudflare addresses", sent[1]["message"])
        self.assertIn("it's a network block.", sent[1]["message"])


class UnconfiguredTests(unittest.TestCase):
    """Every server gets both timers. Until its .env has the settings, a run must reach nothing."""

    def run_script(self, name, env_text=None):
        """(exit code, what it printed, whether it tried the network or a program, the state folder's files)."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "scripts").mkdir()
            (root / "state").mkdir()
            for file in ("ntfy.py", "site-block-watch.py", "site-deploy-watch.py"):
                shutil.copy(ROOT / "scripts" / file, root / "scripts" / file)
            if env_text is not None:
                (root / ".env").write_text(env_text)
            r = subprocess.run([sys.executable, "-c", GUARD, str(root / "scripts" / name)], capture_output=True,
                               text=True, env={"PATH": os.environ["PATH"], "STATE_DIRECTORY": str(root / "state"),
                                               "GUARD_MARK": str(root / "mark")})
            return r.returncode, r.stdout + r.stderr, (root / "mark").exists(), os.listdir(root / "state")

    def test_no_env_file_or_empty_settings_reach_nothing_and_exit_0(self):
        empty = "TZ=Etc/UTC\nSITE_BLOCK_HOSTS=\nSITE_BLOCK_COUNTRY=Spain\nSITE_DEPLOY_PROJECT=\nSITE_DEPLOY_ACCOUNT=acct\n"
        for name in ("site-block-watch.py", "site-deploy-watch.py"):
            for env_text in (None, "", empty):
                with self.subTest(script=name, env=env_text):
                    self.assertEqual(self.run_script(name, env_text), (0, "", False, []))

    def test_the_same_run_with_its_setting_does_try(self):
        code, _, tried, _ = self.run_script("site-block-watch.py", "SITE_BLOCK_HOSTS=example.com\n")
        self.assertEqual((code, tried), (0, True))
        self.assertTrue(self.run_script("site-deploy-watch.py", "SITE_DEPLOY_ACCOUNT=acct\nSITE_DEPLOY_PROJECT=site\n")[2])

    def test_without_the_warp_container_each_run_says_that_it_can_report_no_block(self):
        code, printed, _, _ = self.run_script("site-block-watch.py", "SITE_BLOCK_HOSTS=example.com\n")
        self.assertEqual(code, 0, "the timer's unit doesn't fail for it: the container is also away while it restarts")
        self.assertIn("The warp container isn't running", printed)
        self.assertIn("./homeserver enable automation", printed)

    def test_with_the_warp_container_a_run_says_nothing_about_it(self):
        err, runs = io.StringIO(), script["main"].__globals__
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()), \
                unittest.mock.patch.dict(os.environ, {"STATE_DIRECTORY": folder}), unittest.mock.patch.object(sys, "argv", ["x", "--dry-run"]), \
                unittest.mock.patch.dict(runs, {"warp_proxy": lambda: ("172.18.0.15", 1080), "observe": lambda hosts, proxy: {}}), \
                unittest.mock.patch.dict(runs["ntfy"], {"load_env": lambda: {"SITE_BLOCK_HOSTS": "example.com"}}):
            script["main"]()
        self.assertEqual(err.getvalue(), "")


class Routes:
    """build_opener for fetch: the direct way and WARP's proxy each answer, are blocked, or say 403."""

    def __init__(self, direct, warp):
        self.ways, self.tried = {"direct": direct, "warp": warp}, []

    def __call__(self, *handlers):
        way = "warp" if handlers else "direct"
        if handlers:
            self.proxy = handlers[0].proxies["https"]

        class Opener:
            def open(_, request, timeout):
                self.tried.append(way)
                if self.ways[way] == "blocked":
                    raise urllib.error.URLError(OSError(101, "Network is unreachable"))
                if self.ways[way] == "403":
                    raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)
                return f"answer {way}"
        return Opener()


class FetchTest(unittest.TestCase):
    REQUEST = urllib.request.Request("https://acct.r2.cloudflarestorage.com/bucket/status.json", data=b"{}",
                                     method="PUT")

    def fetch(self, direct, warp, proxy=("172.18.0.15", 1080)):
        self.routes, log = Routes(direct, warp), io.StringIO()
        with contextlib.redirect_stderr(log):
            try:
                return fetch(self.REQUEST, proxy=lambda: proxy, build=self.routes)
            finally:
                self.log = log.getvalue()

    def test_an_answer_directly_never_asks_warp(self):
        self.assertEqual(self.fetch("ok", "blocked"), "answer direct")
        self.assertEqual((self.routes.tried, self.log), (["direct"], ""))

    def test_blocked_directly_goes_through_warp_with_one_quiet_line(self):
        self.assertEqual(self.fetch("blocked", "ok"), "answer warp")
        self.assertEqual(self.routes.proxy, "http://172.18.0.15:1080")
        self.assertEqual(self.log, "acct.r2.cloudflarestorage.com: no answer directly, went through WARP\n")

    def test_down_both_ways_fails(self):
        with self.assertRaises(urllib.error.URLError):
            self.fetch("blocked", "blocked")
        self.assertEqual((self.routes.tried, self.log), (["direct", "warp"], ""))

    def test_blocked_without_warp_running_fails_with_the_direct_error(self):
        with self.assertRaisesRegex(urllib.error.URLError, "Network is unreachable"):
            self.fetch("blocked", "ok", proxy=None)
        self.assertEqual(self.routes.tried, ["direct"])

    def test_an_http_error_is_an_answer_and_not_retried(self):
        with self.assertRaises(urllib.error.HTTPError):
            self.fetch("403", "ok")
        self.assertEqual(self.routes.tried, ["direct"])


if __name__ == "__main__":
    unittest.main()
