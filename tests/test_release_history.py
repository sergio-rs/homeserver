"""The custom formats in scripts/arr-init.py, scored against real release names (the fixture
scripts/release-history.py exports). A failure lists each name whose result changed: check the
list is what the change meant, then run scripts/release-history.py --rescore to accept it."""
import collections
import json
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
history = runpy.run_path(str(ROOT / "scripts/release-history.py"))


def release(title, **facts):
    return {"title": title, "app": "sonarr", "profile": "spanish", "languages": [0], "original": 1,
            "resolution": 1080, "source": "web", "modifier": None, "group": None, **facts}


class EvaluatorTests(unittest.TestCase):
    def formats(self, item, groups=None):
        return history["evaluate"](item, groups or {})[0]

    def test_spanish_language_and_not_lat_spa(self):
        self.assertIn("Castellano", self.formats(release("Show.S01E01.1080p.WEB.SPA", languages=[3])))
        self.assertNotIn("Castellano", self.formats(release("Show.S01E01.1080p.WEB.LAT-SPA", languages=[3])))

    def test_unknown_language_counts_as_the_original(self):
        # Dark (German original) with no language in the name: not a foreign dub.
        dark = release("Dark.S01E01.1080p.WEB.GERMAN", original=4)
        self.assertNotIn("Foreign dub", self.formats(dark))
        self.assertIn("Foreign dub", self.formats(release("Show.S01E01.1080p.WEB.GERMAN", languages=[4])))

    def test_optional_specs_need_one(self):
        self.assertIn("SD", self.formats(release("Show.S01E01.576p", resolution=576)))
        self.assertNotIn("SD", self.formats(release("Show.S01E01.720p", resolution=720)))

    def test_a_radarr_dvd_is_sd_and_an_unknown_quality_is_not(self):
        film = {"app": "radarr", "resolution": 0}
        self.assertIn("SD", self.formats(release("Film.2007.DVDRip", source="dvd", **film)))
        self.assertIn("SD", self.formats(release("Film.2007.BDRip", app="radarr", resolution=480, source="bluray")))
        self.assertNotIn("SD", self.formats(release("Film 2007", source="unknown", **film)))

    def test_a_full_disc_loses_to_any_encode(self):
        def castilian(name):
            return history["evaluate"](release(name, app="radarr", languages=[3], source="tv"), {})
        disc, score = castilian("Logan (2017) [FullBluRay 1080p][Castellano DTS 5.1]")
        self.assertIn("Full disc", disc)
        self.assertLess(score, castilian("Logan (2017) [BluRay 1080p][Castellano DTS 5.1]")[1])
        self.assertNotIn("Full disc", castilian("Film (2017) [Full HD 1080p][Castellano]")[0])

    def test_4k_remux_per_app(self):
        sonarr = release("Show.S01.2160p.BluRay.REMUX", resolution=2160, source="blurayRaw")
        radarr = release("Film.2020.2160p.BluRay.REMUX", app="radarr", resolution=2160, source="bluray",
                         modifier="remux")
        self.assertIn("4K remux fallback", self.formats(sonarr))
        self.assertIn("4K remux fallback", self.formats(radarr))

    def test_group_lists_and_score(self):
        item = release("[Erai-raws] Show - 01 [1080p][Multiple Subtitle]", profile="anime", group="Erai-raws",
                       original=8)
        matched, score = history["evaluate"](item, {"Proven group (anime)": r"^(erai-raws)$"})
        self.assertEqual(["Anime multi-subs", "Proven group (anime)"], matched)
        self.assertEqual(sum(runpy.run_path(str(ROOT / "scripts/arr-init.py"))["ANIME_SCORES"][n] for n in matched),
                         score)

    def test_changes_reports_a_refusal(self):
        item = release("Show.S01E01.1080p.WEB.LATINO")
        item["formats"], item["score"], item["accepted"] = ["1080p"], 10, True
        (verdict, title, *_rest, diff), = history["changes"]({"releases": [item], "groupLists": {}})
        self.assertEqual("now REFUSED", verdict)
        self.assertIn("+Latino only", diff)


@unittest.skipUnless(history["FIXTURE"].exists(), "no release history exported")
class HistoryTests(unittest.TestCase):
    def test_rules_score_the_history_as_recorded(self):
        fixture = json.loads(history["FIXTURE"].read_text())
        found = history["changes"](fixture)
        if not found:
            return
        verdicts = collections.Counter(
            "refused" if v == "now REFUSED" else "accepted" if v == "now ACCEPTED" else "rescored" for v, *_ in found)
        good = sum(v == "now REFUSED" and o in ("imported", "in library") for v, _t, _p, o, _d in found)
        report = "\n".join(f"{v:22} [{p}] {t} ({o}) {d}" for v, t, p, o, d in found[:60])
        self.fail(f"{len(found)} of {len(fixture['releases'])} real names score differently: "
                  f"{verdicts['refused']} now refused ({good} of them worked here), "
                  f"{verdicts['accepted']} now accepted, {verdicts['rescored']} rescored. If that is the "
                  f"change you meant, run scripts/release-history.py --rescore and commit the fixture.\n{report}")


if __name__ == "__main__":
    unittest.main()
