"""scripts/dns-init.py: what it asks of AdGuard Home, new or already set up. The answers are the
ones AdGuard Home v1.0.3 gave."""
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
script = runpy.run_path(str(ROOT / "scripts/dns-init.py"))
BASE = "http://172.18.0.9:3000"


class Fake:
    """AdGuard Home's HTTP API: its first-run page until configured, then a login."""

    def __init__(self, password=None, refuse=False):
        self.password, self.refuse, self.posts = password, refuse, []

    def __call__(self, url, body=None, login=None):
        path = url.removeprefix(BASE)
        if path == "/control/status":
            return (200, "{}") if self.password and login == ("admin", self.password) else (401 if self.password else 302, "")
        if path == "/control/install/get_addresses":
            return (404, "") if self.password else (200, "{}")
        self.posts.append((path, body))
        if path == "/control/dns_config":
            return (200, "") if login == ("admin", self.password) else (401, "")
        if self.refuse:
            return 400, ""
        self.password = body["password"]
        return 200, "OK"


class SetUpTests(unittest.TestCase):
    def test_a_new_one_gets_the_login_from_env_and_keeps_its_page_on_3000(self):
        fake = Fake()
        self.assertEqual(script["set_up"](BASE, "secret", fake), "new")
        path, body = fake.posts[0]
        self.assertEqual(path, "/control/install/configure")
        self.assertEqual((body["username"], body["password"]), ("admin", "secret"))
        self.assertEqual((body["web"]["port"], body["dns"]["port"]), (3000, 53),
                         "TSDProxy and the health check ask port 3000, before and after")

    def test_a_new_one_answers_the_whole_home_without_a_limit(self):
        fake = Fake()
        script["set_up"](BASE, "secret", fake)
        self.assertEqual(fake.posts[1:], [("/control/dns_config", {"ratelimit": 0})])

    def test_one_that_is_set_up_is_left_as_it_is(self):
        fake = Fake(password="secret")
        self.assertEqual(script["set_up"](BASE, "secret", fake), "ready")
        self.assertEqual(fake.posts, [])

    def test_a_login_that_is_not_the_one_in_env_is_said_and_nothing_is_changed(self):
        fake = Fake(password="chosen in the page")
        self.assertEqual(script["set_up"](BASE, "secret", fake), "other login")
        self.assertEqual(fake.posts, [])

    def test_a_refused_setup_stops_with_where_to_look(self):
        with self.assertRaises(SystemExit) as stop:
            script["set_up"](BASE, "secret", Fake(refuse=True))
        self.assertIn("docker logs adguardhome", str(stop.exception))


if __name__ == "__main__":
    unittest.main()
