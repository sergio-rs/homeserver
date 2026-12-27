"""arr-recovery's weekly release-group record: groups that worked here win ties, groups that didn't
lose to anything else. Cases from a real weekly report."""
import contextlib
import copy
import io
import os
import runpy
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
with mock.patch.dict(os.environ, {"MEDIA_LANGUAGE": "es"}):  # the Spanish checks
    recovery = runpy.run_path(str(ROOT / "services/arr-recovery/app.py"))
setup = runpy.run_path(str(ROOT / "scripts/arr-init.py"))
ANIME, SPANISH = recovery["ANIME_PROFILE"], recovery["SPANISH_PROFILE"]
NOW = 1_800_000_000


def files(group, n, profile, audio, subs="", name="Show.S01E01.1080p.WEB"):
    return [{"profile": profile, "file": {"releaseGroup": group, "sceneName": name,
                                          "mediaInfo": {"audioLanguages": audio, "subtitles": subs}}}] * n


LIBRARY = (files("Erai-raws", 40, ANIME, "jpn", "eng/spa/por") + files("Erai-raws", 1, ANIME, "jpn", "eng/por")
           + files("ExampleSubs", 27, ANIME, "jpn", "eng")
           + files("Ralf", 160, SPANISH, "pol/eng", name="Parks.and.Recreation.S07E01.MULTi.1080p.WEB-DL-Ralf")
           + files("Primi", 51, SPANISH, "spa/eng", name="Show.S01E01.Castellano.1080p-Primi")
           + files("FLUX", 49, SPANISH, "eng")  # an English group claiming nothing: not judged
           + files("tiny", 4, ANIME, "jpn", "eng")  # too few to judge
           + files("1080p", 135, ANIME, "jpn", "eng")  # Sonarr's leftover, not a group
           + files("Daemon", 12, ANIME, "und", ""))  # untagged: can't be judged
GRABS = [("EMBER", "open")] * 25 + [("ExampleSubs", "imported")] * 7 + [("ExampleSubs", "failed")] * 27 \
    + [("Erai-raws", "imported")] * 48 + [("Erai-raws", "failed")] * 15 + [("KAF", "failed")] * 4


class RecordTests(unittest.TestCase):
    def test_the_lists_the_first_report_supports(self):
        record = recovery["group_record"](LIBRARY, GRABS)
        self.assertNotIn("1080p", record)
        lists = recovery["group_lists"](record)
        self.assertEqual(sorted(lists["Proven group (anime)"]), ["erai-raws"])  # 40 of 41: 97%
        self.assertEqual(sorted(lists["Problem group (anime)"]), ["ember", "examplesubs"])
        self.assertEqual(sorted(lists["Proven group (Spanish)"]), ["primi"])
        self.assertEqual(sorted(lists["Problem group (Spanish)"]), ["ember", "examplesubs", "ralf"])
        self.assertIn("Spanish subtitles in 0 of 27 files", lists["Problem group (anime)"]["examplesubs"])
        self.assertIn("7 of 34 grabs imported", lists["Problem group (anime)"]["examplesubs"])
        self.assertEqual(lists["Problem group (Spanish)"]["ralf"], "names claim Spanish, 0 of 160 files have it")
        for group in ("flux", "tiny", "daemon", "kaf"):  # nothing claimed, too few, untagged, 4 grabs
            self.assertFalse(any(group in chosen for chosen in lists.values()), group)

    def test_a_problem_keeps_a_group_off_the_proven_list(self):
        record = recovery["group_record"](files("Kaze", 20, ANIME, "jpn", "spa"), [("Kaze", "failed")] * 10)
        lists = recovery["group_lists"](record)
        self.assertEqual(lists["Proven group (anime)"], {})
        self.assertIn("kaze", lists["Problem group (anime)"])

    def test_the_patterns_match_whole_group_names_only(self):
        import re
        pattern = recovery["group_pattern"]({"erai-raws", "ben.the.men"})
        self.assertRegex("Erai-raws".lower(), pattern)
        self.assertIsNone(re.search(pattern, "erai-raws2"))
        self.assertIsNone(re.search(pattern, "benxthexmen"))
        self.assertEqual(recovery["group_pattern"](set()), setup["NO_GROUP"])
        self.assertEqual(recovery["NO_GROUP"], setup["NO_GROUP"])
        self.assertEqual(recovery["GROUP_FORMATS"], setup["GROUP_FORMATS"])


class TickTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = recovery["State"](Path(self.tmp.name) / "recovery.json")

    def arr(self, grabs=()):
        formats = [{"id": i, "name": name, "specifications": [
            {"implementation": "ReleaseGroupSpecification", "fields": [{"name": "value", "value": setup["NO_GROUP"]}]}]}
            for i, name in enumerate(setup["GROUP_FORMATS"], 1)] + [{"id": 9, "name": "Castellano", "specifications": []}]
        puts = []

        def call(path, body=None, method=None):
            if method == "PUT":
                puts.append(copy.deepcopy(body))
                formats[:] = [body if f["id"] == body["id"] else f for f in formats]
                return body
            if path == "customformat":
                return copy.deepcopy(formats)
            if path.startswith("history/since"):
                event = path.rsplit("eventType=", 1)[1]
                return [{"downloadId": f"D{i}", "data": {"releaseGroup": g}} for i, (g, o) in enumerate(grabs)
                        if event == "1" or (event, o) in (("3", "imported"), ("4", "failed"),
                                                          ("downloadIgnored", "removed"))]
            raise AssertionError(path)
        return call, puts, formats

    def tick(self, calls, now, library=LIBRARY):
        with contextlib.redirect_stdout(io.StringIO()):
            return recovery["group_tick"](self.state, calls, library, now)

    def test_weekly_it_fills_the_formats_and_the_library_check_lists_what_moved(self):
        call, puts, formats = self.arr(GRABS)
        self.assertTrue(self.tick({"sonarr": call}, NOW))
        values = {f["name"]: f["specifications"][0]["fields"][0]["value"] for f in formats if f["id"] < 9}
        self.assertEqual(values["Proven group (anime)"], "^(erai\\-raws)$")
        self.assertEqual(values["Problem group (Spanish)"], "^(ember|examplesubs|ralf)$")
        self.assertNotIn("Castellano", [p["name"] for p in puts])
        self.assertFalse(self.tick({"sonarr": call}, NOW + 3600))  # weekly
        sent = []
        digest = recovery["digest_tick"]
        digest(self.state, [], NOW, sent.append)
        self.assertTrue(digest(self.state, [], NOW + 86400, sent.append))
        self.assertIn("Release groups by their record here", sent[0]["message"])
        self.assertIn("- Problem group (Spanish): ralf (names claim Spanish, 0 of 160 files have it)", sent[0]["message"])
        self.assertNotIn("moved", self.state.data["groups"])  # reported once
        # Next week, nothing changed: no PUT and nothing to report.
        count = len(puts)
        self.assertTrue(self.tick({"sonarr": call}, NOW + 7 * 86400))
        self.assertEqual(len(puts), count)
        self.assertNotIn("moved", self.state.data["groups"])

    def test_before_arr_init_made_the_formats_it_tries_again_in_an_hour(self):
        call, _, formats = self.arr(GRABS)
        saved = list(formats)
        formats[:] = [f for f in formats if f["name"] == "Castellano"]
        self.assertFalse(self.tick({"sonarr": call}, NOW))
        formats[:] = saved
        self.assertFalse(self.tick({"sonarr": call}, NOW + 300))
        self.assertTrue(self.tick({"sonarr": call}, NOW + 3600))

    def test_a_failed_history_read_waits_an_hour(self):
        def down(path, body=None, method=None):
            raise TimeoutError("history too slow")
        with self.assertRaises(OSError):
            self.tick({"sonarr": down}, NOW)
        call, _, _ = self.arr(GRABS)
        self.assertFalse(self.tick({"sonarr": call}, NOW + 300))
        self.assertTrue(self.tick({"sonarr": call}, NOW + 3600))


if __name__ == "__main__":
    unittest.main()
