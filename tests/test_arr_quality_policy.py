"""Regression checks for updating existing quality profiles without enabling anime remuxes."""
import copy
import runpy
import unittest
from pathlib import Path


setup = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/arr-init.py"))
FORMATS = ["Castellano", "Castellano (explicit)", "Spanish unverified", "Latino only", "Brazilian dub", "Foreign dub", "Dutch dub", "Multi audio", "2160p", "1080p",
           "Anime multi-subs", "Anime Spanish subs", "Anime Castellano dub", "Anime Latino dub", "Latino without original audio",
           "Anime foreign dub", "4K remux fallback", "SD", "Full disc", *setup["GROUP_FORMATS"]]
CF_IDS = {name: index for index, name in enumerate(FORMATS, 1)}


class ExistingProfileArr:
    name = "sonarr"

    def __init__(self, name):
        self.profile = {"id": 7, "name": name, "items": [], "cutoff": 1,
                        "upgradeAllowed": True, "minFormatScore": 0}
        self.schema = {"items": [
            {"quality": {"id": 3, "name": "WEBDL-1080p"}, "allowed": True},
            {"quality": {"id": 21, "name": "Bluray-2160p Remux"}, "allowed": False},
            {"quality": {"id": 22, "name": "Raw-HD"}, "allowed": False},
            {"quality": {"id": 2, "name": "DVD"}, "allowed": False},
        ], "formatItems": [{"format": CF_IDS[name], "score": 0} for name in FORMATS]}

    def get(self, path):
        return copy.deepcopy(self.schema if path.endswith("/schema") else [self.profile])

    def put(self, path, body):
        assert path == "qualityprofile/7"
        self.profile = body
        return body


class QualityPolicyTests(unittest.TestCase):
    def test_rerun_enables_remux_in_existing_spanish_group(self):
        arr = ExistingProfileArr(setup["PROFILE"])
        setup["spanish_quality_profile"](arr, CF_IDS)
        group = arr.profile["items"][-1]
        self.assertEqual(group["id"], arr.profile["cutoff"])
        self.assertIn("Bluray-2160p Remux", [x["quality"]["name"] for x in group["items"]])
        self.assertTrue(all(x["allowed"] for x in group["items"]))
        raw = next(x for x in arr.profile["items"] if x.get("quality", {}).get("name") == "Raw-HD")
        self.assertFalse(raw["allowed"])
        remux = next(x for x in arr.profile["formatItems"] if x["format"] == CF_IDS["4K remux fallback"])
        self.assertEqual(remux["score"], -500)
        self.assertIn("DVD", [x["quality"]["name"] for x in group["items"]])
        hd = next(x for x in arr.profile["formatItems"] if x["format"] == CF_IDS["1080p"])
        self.assertEqual(hd["score"], 50)
        first = copy.deepcopy(arr.profile)
        setup["spanish_quality_profile"](arr, CF_IDS)
        self.assertEqual(arr.profile, first)

    def test_the_score_that_ends_the_search_can_be_reached(self):
        def cutoff(name, scores):
            arr = ExistingProfileArr(name)
            setup["quality_profile"](arr, name, scores, CF_IDS)
            return arr.profile["cutoffFormatScore"]
        # The best Castilian release there can be, in 4K: 1080p doesn't add to it.
        best = ["Castellano", "Castellano (explicit)", "Multi audio", "2160p", "Proven group (Spanish)"]
        self.assertEqual(cutoff(setup["PROFILE"], setup["SPANISH_SCORES"]),
                         sum(setup["SPANISH_SCORES"][name] for name in best))
        self.assertEqual(cutoff(setup["PROFILE_ANIME"], {"Anime multi-subs": 100, "2160p": 10}), 110)

    def test_anime_rerun_keeps_remux_disabled(self):
        arr = ExistingProfileArr(setup["PROFILE_ANIME"])
        setup["quality_profile"](arr, setup["PROFILE_ANIME"], {"Anime multi-subs": 100}, CF_IDS)
        remux = next(x for x in arr.profile["items"]
                     if x.get("quality", {}).get("name") == "Bluray-2160p Remux")
        self.assertFalse(remux["allowed"])
        dvd = next(x for x in arr.profile["items"] if x.get("quality", {}).get("name") == "DVD")
        self.assertFalse(dvd["allowed"])


class LogLevelTests(unittest.TestCase):
    class HostArr:
        name = "sonarr"

        def __init__(self, level):
            self.host = {"id": 1, "logLevel": level, "bindAddress": "*"}
            self.puts = []

        def get(self, path):
            assert path == "config/host"
            return dict(self.host)

        def put(self, path, body):
            self.puts.append((path, body))
            return body

    def test_debug_logging_is_set_back_to_info(self):
        arr = self.HostArr("debug")
        setup["info_logging"](arr)
        self.assertEqual(arr.puts, [("config/host/1", {"id": 1, "logLevel": "info", "bindAddress": "*"})])

    def test_info_logging_is_left_alone(self):
        arr = self.HostArr("info")
        setup["info_logging"](arr)
        self.assertEqual(arr.puts, [])


if __name__ == "__main__":
    unittest.main()


class LatinoTitleTests(unittest.TestCase):
    """The *arrs match these case-insensitively; Python's re reads this pattern the same way."""

    def test_latino_release_names(self):
        import re
        for name in ("South.Park.1997.S01-S09.1080p.WEB-DL.LAT.ENG", "Show.S01.1080p.LAT-SPA",
                     "Show S01 [LATINO]", "Show.S01.dual-lat.1080p", "Show.S01.1080p.LATAM.WEB-DL",
                     "South.Park.S05.1080p.WEB-DL.DUAL.DD2.0.H.264-ArtdEco",
                     "[A&C] Fullmetal Alchemist Brotherhood [BDRip 1080p] [Multi-Audio] [Multi-Subs] [v2]",
                     "Fullmetal Alchemist - Brotherhood (2009) - S01E18 - 018 - Title [Bluray-1080p v2]-A&C.mkv"):
            self.assertTrue(re.search(setup["LATINO_TITLE"], name, re.I), name)

    def test_names_that_only_contain_lat(self):
        import re
        for name in ("Show.S01E01.The.Latest.1080p", "Platoon.1986.1080p", "La.Casa.De.Papel.S02.Plata",
                     "Show.S01.1080p.SPANISH.ENG", "Show.S01.1080p.WEB-DL.A&CE"):
            self.assertIsNone(re.search(setup["LATINO_TITLE"], name, re.I), name)

    def test_anime_takes_a_latino_dub_only_next_to_the_original_audio(self):
        arr = ExistingProfileArr(setup["PROFILE_ANIME"])
        setup["anime_quality_profile"](arr, CF_IDS)
        score = {name: next(x["score"] for x in arr.profile["formatItems"] if x["format"] == CF_IDS[name])
                 for name in FORMATS}
        self.assertEqual(score["Latino without original audio"], -10000)
        self.assertEqual(score["Latino only"], 0)
        self.assertGreater(score["Anime Latino dub"], score["Anime multi-subs"])  # for dub viewers, a dub beats subs
        self.assertGreater(score["Anime Castellano dub"], score["Anime Latino dub"] + score["Anime multi-subs"])

    def test_anime_films_take_any_language_and_remuxes(self):
        arr = ExistingProfileArr(setup["PROFILE_ANIME"])
        arr.name = "radarr"
        setup["anime_quality_profile"](arr, CF_IDS)
        self.assertEqual(arr.profile["language"], {"id": -1, "name": "Any"})
        group = next(i for i in arr.profile["items"] if i.get("name") == "Accepted")
        self.assertIn("Bluray-2160p Remux", [i["quality"]["name"] for i in group["items"]])

    def test_spanish_profile_still_never_accepts_latino(self):
        arr = ExistingProfileArr(setup["PROFILE"])
        setup["spanish_quality_profile"](arr, CF_IDS)
        item = next(x for x in arr.profile["formatItems"] if x["format"] == CF_IDS["Latino only"])
        self.assertEqual(item["score"], -10000)


class BrazilianDubTests(unittest.TestCase):
    def test_brazilian_dub_release_names(self):
        import re
        for name in ("South Park S02 720p Dublado", "Naruto.Shippuden.S01.1080p.AMZN.WEB-DL.DDP2.0.H.264.DUAL-OLYMPUS",
                     "Naruto Shippuden (2007) - S01E27 - 027 - Impossible Dream [WEBDL-1080p]-OLYMPUS.mkv"):
            self.assertTrue(re.search(setup["BRAZILIAN_TITLE"], name, re.I), name)
        self.assertIsNone(re.search(setup["BRAZILIAN_TITLE"], "Olympus.Has.Fallen.2013.1080p", re.I))


class ForeignDubTests(unittest.TestCase):
    """Films and series dubbed into a language nobody here watches, without English or Spanish."""

    def test_foreign_dub_is_never_accepted(self):
        arr = ExistingProfileArr(setup["PROFILE"])
        setup["spanish_quality_profile"](arr, CF_IDS)
        item = next(x for x in arr.profile["formatItems"] if x["format"] == CF_IDS["Foreign dub"])
        self.assertEqual(item["score"], -10000)

    def test_release_names(self):
        import re
        AnimeDubNameTests.setUpClass()
        specs = AnimeDubNameTests.formats["Foreign dub"]["specifications"]
        names = [x for x in specs if x["implementation"] == "ReleaseTitleSpecification"]
        matches = lambda title: all(bool(re.search(x["fields"][0]["value"], title, re.I)) != x["negate"] for x in names)
        # A release in the title's own language is left alone, whatever its name says.
        original = [x for x in specs if x["implementation"] == "LanguageSpecification"]
        self.assertEqual([(x["fields"][0]["value"], x["negate"]) for x in original], [(-2, True)])
        for title in ("The Legend of Korra 1 tm 4 NL Gesproken", "The Legend of Korra S02E10 720p NL.mkv",
                      "Gen.V.S02E03.U.come.umano.ITA.2160p.AMZN.WEB-DL", "Midnight.in.Paris.2011.FRENCH.1080p.BluRay",
                      "Dune.2021.iTALiAN.MD.1080p.WEB-DL", "Friends 05x03 [German Dub]",
                      # A language in small letters after an episode's title, or before the sound, is a dub.
                      # "The.One.Where.Joey.Speaks.French.1080p" looks the same and is refused with them.
                      "Show.S01E01.Der.Anfang.German.1080p.WEB.h264", "Show.S01E01.Pilot.French.1080p.WEB",
                      "Show.S01E01.German.AC3.1080p.WEB.x264-GRP", "Show.S01E01.French.HDR.2160p",
                      "Show.S01E01.Italian.AC3.1080p.WEBRip", "Show.S01E01.Russian.LostFilm.1080p",
                      "Show S01E01 [German AC3] 1080p"):
            self.assertTrue(matches(title), title)
        for title in ("The.French.Dispatch.2021.1080p.WEB-DL.DDP5.1", "The French Connection (1971) 1080p BluRay",
                      "Gen.V.S02E3.U.come.umano.ITA.ENG.2160p.AMZN.WEB-DL.DDP5.1",
                      "The.Boys.S04.Eng.Fre.Ger.Ita.Por.Spa.2160p.WEBMux", "Dune.2021.GERMAN.DL.1080p.BluRay",
                      "Dune.2021.MULTi.TRUEFRENCH.1080p", "Amelie 2001 1080p BluRay FRENCH [Castellano]",
                      "La Donna Di Sabbia (1964) (BDMux.1080p.ITA.JAP.Subs) (Ebleep).mkv",
                      "The.Bear.S03E01.1080p.WEB.Multi.Subs.ITA.FRE", "Severance.S02E01.1080p.ATVP.WEB-DL.SUB.ITA",
                      "Black Mirror (S06)(2023)(1080p)(Webdl)(VP9)(14 lang-AAC- 2.0) PHDTeam"):
            self.assertFalse(matches(title), title)


class DutchDubTests(unittest.TestCase):
    def test_dutch_names_the_arrs_cant_read(self):
        import re
        AnimeDubNameTests.setUpClass()
        specs = AnimeDubNameTests.formats["Dutch dub"]["specifications"]
        self.assertTrue(all(x["implementation"] == "ReleaseTitleSpecification" for x in specs))
        matches = lambda title: all(bool(re.search(x["fields"][0]["value"], title, re.I)) != x["negate"] for x in specs)
        for title in ("The Legend of Korra 1 tm 4 NL Gesproken", "The Legend of Korra S02E10 720p NL.mkv",
                      "Shrek 2001 1080p NL Audio"):
            self.assertTrue(matches(title), title)
        for title in ("NL.Kitchen.S01E01.1080p.WEB", "Shrek 2001 1080p NL ENG Audio", "Show.S01E01.1080p.NL.Subs.Multi.Subs",
                      "Show.S01E01.1080p.WEB.NL.Subs"):
            self.assertFalse(matches(title), title)

    def test_dutch_dub_is_never_accepted(self):
        arr = ExistingProfileArr(setup["PROFILE"])
        setup["spanish_quality_profile"](arr, CF_IDS)
        item = next(x for x in arr.profile["formatItems"] if x["format"] == CF_IDS["Dutch dub"])
        self.assertEqual(item["score"], -10000)


class CastilianSdTests(unittest.TestCase):
    """Scores of an SD release against an English 4K one, with the profile's minimum (MIN_FORMAT_SCORE)."""

    def test_castilian_dvd_beats_english_4k(self):
        castilian_dvd = setup["SCORE_CASTELLANO"] + setup["SCORE_SD"]
        self.assertGreater(castilian_dvd, setup["SCORE_2160P"])
        self.assertLess(castilian_dvd, setup["SCORE_CASTELLANO"])  # Castilian HD still upgrades it


class ReleaseGroupFormatTests(unittest.TestCase):
    """The formats arr-recovery's weekly group record fills: created empty, never reset by a re-run."""

    def test_a_problem_group_is_a_last_resort_while_refused_formats_stay_refused(self):
        for profile, build, scope in ((setup["PROFILE"], "spanish_quality_profile", "Spanish"),
                                      (setup["PROFILE_ANIME"], "anime_quality_profile", "anime")):
            arr = ExistingProfileArr(profile)
            setup[build](arr, CF_IDS)
            score = {name: next(x["score"] for x in arr.profile["formatItems"] if x["format"] == CF_IDS[name])
                     for name in FORMATS}
            minimum = arr.profile["minFormatScore"]
            self.assertGreater(score[f"Problem group ({scope})"], minimum)  # still grabbed if it's all there is
            self.assertLess(score[f"Problem group ({scope})"], 0)           # but anything else wins
            self.assertGreater(score[f"Proven group ({scope})"], 0)
            for refused in ("Brazilian dub", "Latino without original audio" if scope == "anime" else "SD"):
                self.assertLess(score[refused], minimum, refused)

    def test_a_rerun_creates_the_group_formats_empty_and_keeps_their_lists(self):
        class Arr:
            name = "sonarr"

            def __init__(self):
                self.formats, self.puts = [], []

            def get(self, path):
                return copy.deepcopy(self.formats)

            def post(self, path, body):
                body = dict(body, id=len(self.formats) + 1)
                self.formats.append(body)
                return body

            def put(self, path, body):
                self.puts.append(body["name"])
                self.formats = [body if f["id"] == body["id"] else f for f in self.formats]
                return body
        arr = Arr()
        setup["custom_formats"](arr, setup["format_specs"](arr.name, 3))
        made = {f["name"]: f for f in arr.formats}
        for name in setup["GROUP_FORMATS"]:
            value = made[name]["specifications"][0]["fields"][0]["value"]
            self.assertEqual(value, setup["NO_GROUP"])
        import re
        self.assertIsNone(re.search(setup["NO_GROUP"], "erai-raws"))
        self.assertIsNone(re.search(setup["NO_GROUP"], ""))
        filled = next(f for f in arr.formats if f["name"] == "Proven group (anime)")
        filled["specifications"][0]["fields"][0]["value"] = "^(erai-raws|judas)$"  # the weekly tick's
        setup["custom_formats"](arr, setup["format_specs"](arr.name, 3))
        self.assertNotIn("Proven group (anime)", arr.puts)
        kept = next(f for f in arr.formats if f["name"] == "Proven group (anime)")
        self.assertEqual(kept["specifications"][0]["fields"][0]["value"], "^(erai-raws|judas)$")


class AnimeDubNameTests(unittest.TestCase):
    """The anime dub formats, applied as Sonarr does: every required spec must match, case-insensitively."""

    @classmethod
    def setUpClass(cls):
        class CaptureArr:
            name = "sonarr"
            bodies = {}

            def get(self, path):
                return []

            def post(self, path, body):
                self.bodies[body["name"]] = body
                return {"id": len(self.bodies), **body}

        arr = CaptureArr()
        setup["custom_formats"](arr, setup["format_specs"](arr.name, 3))
        cls.formats = arr.bodies

    def matches(self, name, title):
        import re
        return all(bool(re.search(s["fields"][0]["value"], title, re.I)) != s["negate"]
                   for s in self.formats[name]["specifications"])

    def formats_of(self, title):
        return {n for n in ("Anime Castellano dub", "Anime Latino dub", "Latino without original audio",
                            "Anime foreign dub")
                if self.matches(n, title)}

    def test_anime_foreign_dub_is_never_accepted(self):
        arr = ExistingProfileArr(setup["PROFILE_ANIME"])
        setup["anime_quality_profile"](arr, CF_IDS)
        item = next(x for x in arr.profile["formatItems"] if x["format"] == CF_IDS["Anime foreign dub"])
        self.assertEqual(item["score"], -10000)

    def test_spanish_subs_tag_is_not_a_dub(self):
        tagged = "[Erai-raws] Chainsaw Man - 01 [1080p] [SubsES]"
        self.assertTrue(self.matches("Anime Spanish subs", tagged))
        self.assertEqual(self.formats_of(tagged), set())
        self.assertFalse(self.matches("Anime Spanish subs", "[Erai-raws] Chainsaw Man - 01 [1080p][Multiple Subtitle]"))

    def test_release_names_from_the_indexers(self):
        both = {"Anime Castellano dub", "Anime Latino dub"}
        for title, expected in (
            ("[GapMoe] Attack on Titan - S01 (BD 1080p AV1  Opus 2.0) (Multi-Audio) (ES/LAT)", both),
            ("Frieren: Beyond Journey's End - 002 [[Majo] Sousou no Frieren [BD 1080p] Dual Audio] [SPANISH] [LATINO]", both),
            ("[Waruna] Cowboy Bebop (BD 1440x1080 x264 AC3-FLAC)(CAT-JAP-ESP)(Subs ESP)", {"Anime Castellano dub"}),
            ("Hunter.x.hunter.S01E02.2011.1080p.AnimeBox.WEB-DL.AVC.ESP-JAP-CAT.AAC", {"Anime Castellano dub"}),
            ("[ToonsHub] Chainsaw Man (Multi Dub) - S01E02 (WEB 1080p x264 AAC) (English Spanish Portuguese)",
             {"Anime Castellano dub"}),
            ("Cyberpunk: Edgerunners S01 (2022) Multi-Audio [Netflix 1080p HEVC E-OPUS 5.1] [SPANISH]",
             {"Anime Castellano dub"}),
            ("Demon.Slayer.Kimetsu.no.Yaiba..2019.1080p.WEB-DL.LAT.JAP.ENG", {"Anime Latino dub"}),
            ("Dragon Ball Z Season 1 BrRip FullHD 1080p Spa Latino, Japanese, English + Sub", {"Anime Latino dub"}),
            ("[A&C] Fullmetal Alchemist Brotherhood [BDRip 1080p] [Multi-Audio] [Multi-Subs] [v2]", {"Anime Latino dub"}),
            ("Dragon Ball GT - 023 [Latino] [1440x1080] [Animax] [WEBDL]", {"Latino without original audio"}),
            ("Dragon.Ball.GT.S01E01-64.1996-1997.BDMux.1080p.HEVC.AAC.ITA", {"Anime foreign dub"}),
            ("Naruto Shippuden 001 [German Dub] [1080p]", {"Anime foreign dub"}),
            ("One Piece - 1001 VF 1080p", {"Anime foreign dub"}),
            ("Bleach S01 1080p BluRay ITA JAP x265", set()),
            ("Boruto 001 [1080p] SUB ITA", set()),
            ("One Piece 1001 VOSTFR 1080p", set()),
            ("[Feibanyama] Cyberpunk Edgerunners S02E01 [NF WebRip 1080p H265 Veryslow EAC3 Multi-Audio Multi-Subs]",
             set()),
            # Subtitles, not dubs.
            ("[D-SnF] Code Geass - 02-03 [MKV x264 1280x720 AAC BD-Rip SUB-ESP]", set()),
            ("Hunter.x.Hunter.S01E002.1080p.Multi.Subs.AAC.x265-DLKING [SPANISH]", set()),
            ("[Erai-raws] Jujutsu Kaisen - 02 [1080p][Multiple Subtitle] [ENG][POR-BR][SPA-LA][SPA][ARA]", set()),
            ("[Erai-raws] Boruto - 02 [1080p][Multiple Subtitle] [ENG][FRE][GER][ITA][RUS]", set()),
            ("[Kakumei Subs] Sousou no Frieren - 02 [Web 1080p][HEVC 10bit][Sub. Español Latino]",
             {"Latino without original audio"}),
        ):
            self.assertEqual(self.formats_of(title), expected, title)
