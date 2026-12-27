"""scripts/kuma_push.py, and how deploy.py turns a run into the light of Kuma's "Deploy" monitor."""
import hashlib
import json
import re
import runpy
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
kuma = runpy.run_path(str(ROOT / "scripts/kuma_push.py"))
deploy = runpy.run_path(str(ROOT / "scripts/deploy.py"))
push, token, kuma_light = kuma["push"], kuma["token"], deploy["kuma_light"]


class Opened:
    def __init__(self):
        self.urls = []

    def __call__(self, url, timeout):
        self.urls.append(url)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class PushTests(unittest.TestCase):
    def test_it_pushes_to_the_token_both_sides_derive(self):
        opened = Opened()
        self.assertTrue(push("Deploy", False, "failed: x", {"KUMA_PASSWORD": "pw"}, base="http://k:3001", opener=opened))
        url = urlparse(opened.urls[0])
        self.assertEqual(url.path, f"/api/push/{token('Deploy', 'pw')}")
        self.assertEqual(parse_qs(url.query), {"status": ["down"], "msg": ["failed: x"]})

    def test_the_token_is_what_monitoring_kuma_cjs_makes(self):
        expected = hashlib.sha256(b"kuma-push:Debrid mount:pw").hexdigest()[:32]
        self.assertEqual(token("Debrid mount", "pw"), expected)
        self.assertIn("'kuma-push:' + target.name + ':' + credentials.password",
                      (ROOT / "scripts/monitoring-kuma.cjs").read_text())

    def test_without_a_kuma_password_or_a_kuma_nothing_is_sent_and_nothing_raises(self):
        opened = Opened()
        self.assertFalse(push("Deploy", True, "deployed", {}, base="http://k", opener=opened))
        self.assertEqual(opened.urls, [])

        def refuses(url, timeout):
            raise OSError("refused")
        self.assertFalse(push("Deploy", True, "deployed", {"KUMA_PASSWORD": "pw"}, base="http://k", opener=refuses))

    def test_both_monitors_are_push_monitors_in_the_shipped_checks(self):
        monitors = {m["name"]: m for m in json.loads((ROOT / "config/monitoring/monitors.json").read_text())}
        for name in ("Deploy", "Debrid mount"):
            self.assertTrue(monitors[name]["push"])
            self.assertNotIn("url", monitors[name])


class CadenceTests(unittest.TestCase):
    def timer_seconds(self, service):
        text = (ROOT / "scripts/bootstrap-host.sh").read_text()
        timer = text.split(f"/etc/systemd/system/{service}.timer", 1)[1].split("EOF2", 2)[1]
        amount, unit = re.search(r"OnUnitActiveSec=(\d+)(min|h)", timer).groups()
        return int(amount) * (3600 if unit == "h" else 60)

    def monitors(self):
        return {m["name"]: m for m in json.loads((ROOT / "config/monitoring/monitors.json").read_text())}

    def test_each_monitor_waits_longer_than_twice_its_timers_cadence(self):
        for name, service in (("Deploy", "homeserver-deploy"), ("Debrid mount", "homeserver-mount-watch")):
            self.assertGreater(self.monitors()[name]["interval"], 2 * self.timer_seconds(service), name)

    def test_neither_is_in_the_group_the_public_site_light_reads(self):
        for name in ("Deploy", "Debrid mount"):
            self.assertEqual(self.monitors()[name]["statusGroup"], "Internal")


class DeployLightTests(unittest.TestCase):
    def test_up_to_date_and_updated_are_deployed(self):
        for status in ("up to date", "updated"):
            self.assertEqual(kuma_light({"status": status}), (True, "deployed"))

    def test_behind_counts_the_commits_and_stays_up(self):
        self.assertEqual(kuma_light({"status": "waiting", "commits": ["a x", "b y"]}), (True, "behind 2"))

    def test_a_rollback_and_a_version_that_failed_before_are_down(self):
        self.assertEqual(kuma_light({"status": "rolled back", "message": "not healthy"}), (False, "failed: not healthy"))
        self.assertEqual(kuma_light({"status": "rollback failed", "message": "apps down"}), (False, "failed: apps down"))
        self.assertFalse(kuma_light({"status": "up to date", "bad": True, "message": "m"})[0])

    def test_every_run_pushes_so_the_monitor_never_times_out(self):
        for result in ({"status": "off"}, {"status": "offline"}, {"status": "unverified"}, {"status": "waiting"}):
            self.assertTrue(kuma_light(result)[0])


if __name__ == "__main__":
    unittest.main()
