"""Backups, passwords, money, photos and documents stay out of the other apps' reach: which containers share
a network with each is a list, and one more on it fails here."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KUMA = "uptime-kuma"  # asks each one whether it answers (config/monitoring/monitors.json)
SURE = {"sure-web", "sure-worker", "sure-schedule", "sure-backup", "sure-postgres", "sure-redis"}
IMMICH = {"immich-server", "immich-machine-learning", "immich-postgres", "immich-redis"}
# {container: every other one that shares a network with it}
MAY_REACH = {
    "backrest": {KUMA},
    "vaultwarden": {KUMA},
    "sure-web": SURE | {KUMA, "sure-statements"},
    "sure-statements": {KUMA, "sure-web"},  # asks for no sign-in, and what it takes goes into Sure
    **{name: SURE for name in SURE - {"sure-web"}},
    "immich-server": IMMICH | {KUMA},
    **{name: IMMICH for name in IMMICH - {"immich-server"}},
    "paperless": {KUMA, "paperless-redis"},
    "paperless-redis": {"paperless"},
}


def services():
    """{service: its text}, with the text of the file's x- blocks it merges (no YAML parser in the
    standard library)."""
    found = {}
    for path in sorted(ROOT.glob("stacks/*/compose.yaml")):
        text = path.read_text()
        shared = dict(re.findall(r"^x-[a-z-]+: &([a-z-]+)\n((?:(?:  .*)?\n)+)", text, re.M))
        body = "".join(re.split(r"^services:\n", text, maxsplit=1, flags=re.M)[1:])  # a module can have none
        body = re.split(r"^(?=[a-z])", body, maxsplit=1, flags=re.M)[0]
        for block in re.split(r"^  (?=[a-z0-9-]+:\n)", body, flags=re.M):
            name = re.match(r"([a-z0-9-]+):\n", block)
            if name:
                found[name[1]] = block + "".join(shared[a] for a in re.findall(r"^    <<: \*([a-z-]+)", block, re.M))
    return found


def networks(text):
    """The networks a service is on. One that names none is on Compose's "default", with any other such."""
    inline = re.search(r"^ +networks: \[(.*)\]", text, re.M)
    if inline:
        return set(re.split(r", *", inline[1]))
    listed = re.search(r"^ +networks:\n((?: +- .*\n)+)", text, re.M)
    if listed:
        return set(re.findall(r"- (\S+)", listed[1]))
    mode = re.search(r"^ +network_mode: (\S+)", text, re.M)
    if not mode:
        return {"default"}
    return networks(services()[mode[1].split(":")[1]]) if mode[1].startswith("service:") else {mode[1]}


SERVICES = services()
NETWORKS = {name: networks(text) for name, text in SERVICES.items()}


class SeparateNetworksTests(unittest.TestCase):
    def test_only_the_listed_containers_share_a_network_with_them(self):
        self.assertIn("proxy", NETWORKS["radarr"], "the apps' shared network")
        for name, allowed in MAY_REACH.items():
            with self.subTest(name):
                self.assertNotIn("host", NETWORKS[name])
                near = {other for other, nets in NETWORKS.items() if other != name and nets & NETWORKS[name]}
                self.assertEqual(near, allowed - {name})

    def test_uptime_kuma_shares_a_network_with_every_app_it_checks(self):
        for monitor in json.loads((ROOT / "config/monitoring/monitors.json").read_text()):
            if "url" in monitor:
                app = re.match(r"http://([a-z0-9-]+)", monitor["url"])[1]
                with self.subTest(app):
                    self.assertTrue(NETWORKS[app] & NETWORKS[KUMA])

    def test_the_dashboard_shares_a_network_with_every_app_a_widget_asks(self):
        asked = re.findall(r"^ +url: http://([a-z0-9-]+)", (ROOT / "config/homepage/services.yaml").read_text(), re.M)
        self.assertIn("jellyfin", asked)
        for app in asked:
            with self.subTest(app):
                self.assertTrue(NETWORKS[app] & NETWORKS["homepage"])


class LeastSecretsTests(unittest.TestCase):
    def test_the_dashboard_gets_no_login_to_the_backups(self):
        self.assertNotIn("BACKREST", SERVICES["homepage"])

    def test_the_money_database_gets_only_its_password(self):
        self.assertEqual(re.findall(r"sure/config\S*", SERVICES["sure-postgres"]), ["sure/config/postgres.env"])

    def test_music_share_writes_only_the_inbox(self):
        self.assertEqual(re.findall(r"^      - \S*music-sync\S*:(/.+)$", SERVICES["music-share"], re.M),
                         ["/data:ro", "/data/inbox"])


if __name__ == "__main__":
    unittest.main()
