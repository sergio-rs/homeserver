"""Setup steps reach the apps at their Docker network address, never their tailnet name.

The server may run Tailscale with accept-dns=false and know its apps' tailnet names only from
/etc/hosts, which needs root to update: a newly enabled app has no entry yet, so a setup step
that waited on https://<app>.<tailnet> failed with "did not become reachable" (Music, Photos).
"""
import runpy
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ENV = {"TS_TAILNET": "example.ts.net"}


def load(name):
    return runpy.run_path(str(ROOT / "scripts" / name))


class InternalUrlTests(unittest.TestCase):
    def test_navidrome_setup_uses_the_container_address(self):
        navidrome = load("media-init.py")["navidrome"]
        urls = []
        with mock.patch.dict(navidrome.__globals__, {
                "container_ip": lambda name: {"navidrome": "172.18.0.9"}[name],
                "wait_healthy": urls.append,
                "request": lambda method, url, *a, **k: urls.append(url),
                "set_env": lambda *a: None}):
            navidrome(ENV)
        self.assertEqual(urls[:2], ["http://172.18.0.9:4533/ping", "http://172.18.0.9:4533/auth/createAdmin"])

    def test_jellyfin_setup_uses_the_container_address(self):
        jellyfin = load("media-init.py")["jellyfin"]
        urls = []

        def request(method, url, *a, **k):
            urls.append(url)
            return {"StartupWizardCompleted": True}
        with mock.patch.dict(jellyfin.__globals__, {
                "container_ip": lambda name: {"jellyfin": "172.18.0.8"}[name],
                "wait_healthy": urls.append, "request": request}):
            jellyfin(ENV)
        self.assertTrue(urls and all(u.startswith("http://172.18.0.8:8096/") for u in urls), urls)

    def test_skip_intro_and_metadata_use_the_container_address(self):
        url = load("jellyfin-skip-intro.py")["jellyfin_url"]
        with mock.patch.dict(url.__globals__, {"container_ip": lambda name: {"jellyfin": "172.18.0.8"}[name]}):
            self.assertEqual(url(), "http://172.18.0.8:8096")
        self.assertIn('skip_intro["jellyfin_url"]()', (ROOT / "scripts/jellyfin-metadata.py").read_text())

    def test_no_setup_script_calls_a_tailnet_url(self):
        # TS_TAILNET may only appear where it's written into an app's settings for clients.
        for name in ("media-init.py", "jellyfin-skip-intro.py", "jellyfin-metadata.py", "photos-init.py",
                     "seerr-init.py", "sync-init.py", "monitoring-init.py", "arr-init.py", "manga-init.py"):
            for line in (ROOT / "scripts" / name).read_text().splitlines():
                if "TS_TAILNET" in line:
                    self.assertRegex(line, r"external|applicationUrl", f"{name}: {line.strip()}")


if __name__ == "__main__":
    unittest.main()
