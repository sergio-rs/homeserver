"""How scripts/jellyfin-skip-intro.py picks plugin versions, repositories and install states."""
import runpy
import unittest
from pathlib import Path

script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/jellyfin-skip-intro.py"))

# Shape of GET /Packages on Jellyfin 12.1 (October 2026), trimmed.
PACKAGES = [
    {"name": "Local Intros", "guid": "07d8", "versions": [{"version": "5.0.0.0", "targetAbi": "12.0.0.0"}]},
    {"name": "Chapter Segments Provider", "guid": "698b", "versions": [
        {"version": "6.0.0.0", "targetAbi": "13.0.0.0", "repositoryUrl": "repo"},
        {"version": "5.0.0.0", "targetAbi": "12.0.0.0", "repositoryUrl": "repo"},
        {"version": "4.0.0.0", "targetAbi": "10.11.0.0", "repositoryUrl": "repo"},
    ]},
]


class SkipIntroTests(unittest.TestCase):
    def test_newest_version_the_server_can_load(self):
        guid, version = script["latest_version"](PACKAGES, "12.1.0", "Chapter Segments Provider")
        self.assertEqual(guid, "698b")
        self.assertEqual(version["version"], "5.0.0.0")

    def test_server_older_than_every_version(self):
        with self.assertRaises(SystemExit):
            script["latest_version"](PACKAGES, "10.9.0", "Chapter Segments Provider")

    def test_plugin_state(self):
        def state(plugins):
            return script["plugin_state"](plugins, "Chapter Segments Provider")
        self.assertEqual(state([{"Name": "TMDb", "Status": "Active"}]), "missing")
        self.assertEqual(state([{"Name": "Chapter Segments Provider", "Status": "Restart"}]), "restart")
        self.assertEqual(state([{"Name": "Chapter Segments Provider", "Status": "Active"}]), "active")
        self.assertEqual(state([{"Name": "Chapter Segments Provider", "Status": "Malfunctioned"}]), "Malfunctioned")

    def test_updated_plugin_reads_the_new_version(self):
        plugins = [{"Name": "Chapter Segments Provider", "Status": "Superseded"},
                   {"Name": "Chapter Segments Provider", "Status": "Active"}]
        self.assertEqual(script["plugin_state"](plugins, "Chapter Segments Provider"), "active")

    def test_adds_only_missing_repositories(self):
        stable = {"Name": "Jellyfin Stable", "Url": "https://repo.jellyfin.org/files/plugin/manifest.json", "Enabled": True}
        wanted = [("Intro Skipper", "https://intro-skipper.org/manifest.json")]
        repos = script["with_repositories"]([stable], wanted)
        self.assertEqual(repos[0], stable)
        self.assertEqual(repos[1], {"Name": "Intro Skipper", "Url": "https://intro-skipper.org/manifest.json", "Enabled": True})
        self.assertIsNone(script["with_repositories"](repos, wanted))


if __name__ == "__main__":
    unittest.main()
