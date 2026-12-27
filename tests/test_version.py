"""scripts/version.py: the order of release tags (the dated ones included), the next version, the
release a version's notes start after, and the channels a release reaches."""
import random
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/version.py"
version = runpy.run_path(str(SCRIPT))
DATED = ["v2026.11.1", "v2026.11.2", "v2026.11.3", "v2026.11.4", "v2026.11.5"]
ORDER = DATED + ["v2026.11.10", "v2026.12.1", "v2027.1.1",
                 "v1.0.0-beta.1", "v1.0.0-beta.2", "v1.0.0-beta.10", "v1.0.0-rc.1", "v1.0.0-rc.2", "v1.0.0",
                 "v1.0.1", "v1.0.10", "v1.1.0-beta.1", "v1.1.0-rc.1", "v1.1.0", "v1.10.0", "v2.0.0-beta.1", "v2.0.0"]


class OrderTests(unittest.TestCase):
    def test_every_shuffle_sorts_to_the_one_order(self):
        for seed in range(50):
            tags = ORDER[:]
            random.Random(seed).shuffle(tags)
            self.assertEqual(version["ordered"](tags), ORDER)

    def test_a_dated_release_is_never_newer_than_a_version(self):
        self.assertEqual(version["newest"](DATED + ["v1.0.0-beta.1"]), "v1.0.0-beta.1")
        self.assertEqual(version["newest"](["v1.0.0-beta.1", "v2026.11.5", "v2030.1.1"]), "v1.0.0-beta.1")
        self.assertEqual(version["newest"](DATED), "v2026.11.5")

    def test_other_names_are_no_release(self):
        for name in ("v1.0", "v1.0.0-alpha.1", "v1.0.0-beta", "v1.0.0-beta.1.2", "1.0.0", "v1.0.0+build", "vnext",
                     "v2026.11.5-beta.1", "v1.0.0\n", ""):
            self.assertIsNone(version["key"](name), name)
        self.assertEqual(version["ordered"](["vnext", "v1.0.0", "v1.0"]), ["v1.0.0"])
        self.assertIsNone(version["newest"]([]))

    def test_which_is_a_pre_release(self):
        self.assertTrue(version["prerelease"]("v1.0.0-beta.1"))
        self.assertTrue(version["prerelease"]("v1.2.0-rc.3"))
        for tag in ("v1.0.0", "v2026.11.5", "nonsense"):
            self.assertFalse(version["prerelease"](tag), tag)


class NextTests(unittest.TestCase):
    def test_the_first_version_after_the_dated_releases_is_the_final_1_0_0_unless_a_pre_release_is_asked_for(self):
        self.assertEqual(version["following"](DATED), "v1.0.0")
        self.assertEqual(version["following"]([]), "v1.0.0")
        self.assertEqual(list(version["choices"](DATED).items()),
                         [("final", "v1.0.0"), ("beta", "v1.0.0-beta.1"), ("rc", "v1.0.0-rc.1")])
        self.assertEqual(version["following"](DATED, "beta"), "v1.0.0-beta.1")
        self.assertEqual(version["channels"](version["following"](DATED)), ["beta", "stable"])

    def test_each_release_offers_what_can_follow_it_the_usual_one_first(self):
        for last, offered in (
                ("v1.0.0-beta.1", {"beta": "v1.0.0-beta.2", "rc": "v1.0.0-rc.1", "final": "v1.0.0"}),
                ("v1.0.0-beta.9", {"beta": "v1.0.0-beta.10", "rc": "v1.0.0-rc.1", "final": "v1.0.0"}),
                ("v1.0.0-rc.1", {"rc": "v1.0.0-rc.2", "final": "v1.0.0"}),
                ("v1.0.0", {"patch": "v1.0.1", "minor": "v1.1.0", "beta": "v1.1.0-beta.1", "rc": "v1.1.0-rc.1"}),
                ("v1.0.1", {"patch": "v1.0.2", "minor": "v1.1.0", "beta": "v1.1.0-beta.1", "rc": "v1.1.0-rc.1"}),
                ("v1.1.0-beta.3", {"beta": "v1.1.0-beta.4", "rc": "v1.1.0-rc.1", "final": "v1.1.0"})):
            tags = DATED + ORDER[ORDER.index("v1.0.0-beta.1"):ORDER.index(last) + 1] if last in ORDER else DATED + [last]
            self.assertEqual(list(version["choices"](tags).items()), list(offered.items()), last)
            self.assertEqual(version["following"](tags), next(iter(offered.values())))
            for kind, tag in offered.items():
                self.assertEqual(version["following"](tags, kind), tag)
                self.assertIsNone(version["problem"](tag, tags), "what it proposes passes the workflow's check")

    def test_a_kind_that_would_go_backwards_is_refused(self):
        for last, kind in (("v1.0.0-rc.1", "beta"), ("v1.0.0-beta.1", "patch"), ("v1.0.0", "final"), ("v2026.11.5", "minor")):
            with self.assertRaises(SystemExit) as refused:
                version["following"](DATED + [last], kind)
            self.assertIn(f"Not {kind}", str(refused.exception))


class CheckTests(unittest.TestCase):
    def test_a_new_tag_must_be_a_version_newer_than_every_release(self):
        problem = version["problem"]
        self.assertIsNone(problem("v1.0.0-beta.1", DATED + ["v1.0.0-beta.1"]))
        self.assertIn("release tags are vMAJOR.MINOR.PATCH", problem("v2026.11.6", DATED + ["v2026.11.6"]))
        self.assertIn("release tags are vMAJOR.MINOR.PATCH", problem("v1.0", DATED))
        self.assertIn("isn't newer than v1.0.0", problem("v1.0.0-rc.2", ["v1.0.0-rc.1", "v1.0.0", "v1.0.0-rc.2"]))
        self.assertIn("isn't newer than v1.1.0-beta.1", problem("v1.0.1", ["v1.0.0", "v1.1.0-beta.1", "v1.0.1"]))


class NotesSpanTests(unittest.TestCase):
    TAGS = DATED + ["v1.0.0-beta.1", "v1.0.0-beta.2", "v1.0.0-rc.1", "v1.0.0", "v1.0.1", "v1.1.0-beta.1", "v1.1.0"]

    def test_a_pre_release_starts_after_the_release_before_it(self):
        for tag, before in (("v1.0.0-beta.1", "v2026.11.5"), ("v1.0.0-beta.2", "v1.0.0-beta.1"),
                            ("v1.0.0-rc.1", "v1.0.0-beta.2"), ("v1.1.0-beta.1", "v1.0.1")):
            self.assertEqual(version["previous"](tag, self.TAGS), before, tag)

    def test_a_final_version_starts_after_the_final_one_before_it(self):
        for tag, before in (("v1.0.0", "v2026.11.5"), ("v1.0.1", "v1.0.0"), ("v1.1.0", "v1.0.1"),
                            ("v2026.11.5", "v2026.11.4"), ("v2026.11.1", None)):
            self.assertEqual(version["previous"](tag, self.TAGS), before, tag)


class ChannelTests(unittest.TestCase):
    def test_a_pre_release_reaches_the_beta_channel_only_before_1_0_0_and_after_it(self):
        for tag in ("v1.0.0-beta.1", "v1.0.0-beta.2", "v1.0.0-rc.1", "v1.1.0-beta.1", "v1.1.0-rc.1", "v2.0.0-beta.1"):
            self.assertEqual(version["channels"](tag), ["beta"], tag)

    def test_a_final_version_reaches_both_channels(self):
        for tag in ("v1.0.0", "v1.0.1", "v1.1.0", "v2.0.0"):
            self.assertEqual(version["channels"](tag), ["beta", "stable"], tag)

    def test_a_name_that_is_no_release_reaches_none(self):
        for tag in ("v1.0", "v1.0.0-alpha.1", "vfinal"):
            self.assertEqual(version["channels"](tag), [], tag)


class CommandTests(unittest.TestCase):
    """The commands scripts/release.sh and the Release workflow run, in a repository with the real tags' names."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "scripts").mkdir()
        shutil.copy(SCRIPT, self.tmp / "scripts/version.py")
        self.git("init", "-q")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "one")
        for tag in DATED + ["not-a-release", "v0-draft"]:
            self.git("tag", tag)

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.tmp, check=True, capture_output=True)

    def run_it(self, *args):
        return subprocess.run([str(self.tmp / "scripts/version.py"), *args], capture_output=True, text=True)

    def test_the_commands_answer_from_the_repository_tags(self):
        self.assertEqual(self.run_it("newest").stdout, "v2026.11.5\n")
        self.assertEqual(self.run_it("next").stdout, "v1.0.0\n")
        self.assertEqual(self.run_it("choices").stdout, "final v1.0.0\nbeta v1.0.0-beta.1\nrc v1.0.0-rc.1\n")
        self.assertEqual(self.run_it("channels", "v1.0.0").stdout, "beta stable\n")
        self.git("tag", "v1.0.0-beta.1")
        self.assertEqual(self.run_it("newest").stdout, "v1.0.0-beta.1\n")
        self.assertEqual(self.run_it("next").stdout, "v1.0.0-beta.2\n")
        self.assertEqual(self.run_it("next", "final").stdout, "v1.0.0\n")
        self.assertEqual(self.run_it("previous", "v1.0.0-beta.1").stdout, "v2026.11.5\n")
        self.assertEqual(self.run_it("channels", "v1.0.0-beta.1").stdout, "beta\n")
        self.assertEqual(self.run_it("check", "v1.0.0-beta.1").returncode, 0)
        self.assertEqual(self.run_it("prerelease", "v1.0.0-beta.1").returncode, 0)
        self.assertEqual(self.run_it("prerelease", "v1.0.0").returncode, 1)

    def test_a_dated_or_older_tag_fails_the_check_with_the_reason(self):
        self.git("tag", "v2026.11.6")
        r = self.run_it("check", "v2026.11.6")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("release tags are vMAJOR.MINOR.PATCH", r.stderr)
        self.git("tag", "v1.0.0")
        self.git("tag", "v1.0.0-rc.1")
        self.assertIn("v1.0.0-rc.1 isn't newer than v1.0.0", self.run_it("check", "v1.0.0-rc.1").stderr)
        r = self.run_it("next", "final")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Not final", r.stderr)

    def test_anything_else_prints_the_usage(self):
        for args in ((), ("oldest",), ("channels",), ("channels", "nonsense"), ("next", "a", "b")):
            r = self.run_it(*args)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("scripts/version.py newest", r.stderr)


if __name__ == "__main__":
    unittest.main()
