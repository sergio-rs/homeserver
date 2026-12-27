"""Which Spanish a release's audio is, from the titles of its tracks: a lone track titled just
"Spanish" in an international pack was Black Mirror's Latino dub, scored as Castilian."""
import os
import re
import runpy
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
with mock.patch.dict(os.environ, {"MEDIA_LANGUAGE": "es"}):  # the Spanish tags
    adapter = runpy.run_path(str(ROOT / "services/torznab-torrentio/app.py"))
setup = runpy.run_path(str(ROOT / "scripts/arr-init.py"))
recovery = runpy.run_path(str(ROOT / "services/arr-recovery/app.py"))

CZECH = ["Czech", "German", "English", "Spanish", "French", "Hindi", "Hungarian", "Italian"]


def probed(name, tracks, folder=None):
    """An AIOStreams stream whose file was read: tracks are (language, title) pairs, listed in
    parsedFile as AIOStreams does (checked against its real answers)."""
    return {"streamData": {
        "type": "debrid", "service": {"id": "torbox", "cached": True},
        "torrent": {"infoHash": "b" * 40, "seeders": 3}, "filename": name, "size": 900,
        "parsedFile": {"languages": sorted({lang for lang, _ in tracks}), "mediaInfoQuality": "probe",
                       "audioTracks": [{"index": i, "lang": lang, "title": title}
                                       for i, (lang, title) in enumerate(tracks, 1)]}}}


def title(stream):
    return adapter["aiostreams_items"]([stream])[0]["title"]


class AdapterTests(unittest.TestCase):
    def test_a_lone_spanish_track_in_an_international_pack_is_unverified(self):
        tracks = [(lang, {"Spanish": "španělština"}.get(lang, lang)) for lang in CZECH]
        name = title(probed("Black Mirror_S01E01_Národní hymna.mkv", tracks))
        self.assertTrue(name.endswith("[SPANISH] [SpaUnverified]"), name)

    def test_a_track_titled_castilian_says_so(self):
        for track in ("Castellano DD+ 5.1 @ 640 kbps", "European Spanish", "Castilian", "Español (España)"):
            with self.subTest(track):
                name = title(probed("Show.S06E01.2160p.mkv", [("Spanish", track), ("English", "Inglés")]))
                self.assertTrue(name.endswith("[SPANISH] [CASTELLANO]"), name)

    def test_a_spanish_track_titled_latino_is_latino(self):
        name = title(probed("Show.S01E01.1080p.mkv", [("Spanish", "Spanish [Latinoamericano]"), ("English", "")]))
        self.assertTrue(name.endswith("[LATINO]"), name)
        self.assertNotIn("[SPANISH]", name)

    def test_two_spanish_tracks_or_one_beside_latino_are_not_unverified(self):
        both = probed("Show.S03E01.1080p.mkv", [("English", ""), ("Spanish", "Spanish"), ("Spanish", "Spanish")])
        beside = probed("Show.S03E01.1080p.mkv", [("Latino", "Latino"), ("Spanish", "Español")])
        for stream in (both, beside):
            self.assertNotIn("SpaUnverified", title(stream))

    def test_a_name_that_says_latino_is_just_latino(self):
        name = title(probed("Black.Mirror.S01E01.2011.WEB-DL.1080p-Dual-Lat.mkv", [("Spanish", "Spanish"), ("English", "")]))
        self.assertTrue(name.endswith("[LATINO]"), name)

    def test_a_spanish_site_release_needs_no_track_title(self):
        for name in ("Black Mirror [HDTV 1080p][Cap.703].mkv", "Black Mirror 5x02(Castellano.1080p.by.Ercius).mkv"):
            with self.subTest(name):
                self.assertNotIn("SpaUnverified", title(probed(name, [("Spanish", "Spanish"), ("English", "")])))

    def test_unread_files_keep_their_listed_languages(self):
        stream = probed("Show.S01E01.1080p.mkv", [("Spanish", "")])
        del stream["streamData"]["parsedFile"]["audioTracks"]
        stream["streamData"]["parsedFile"]["mediaInfoQuality"] = None
        self.assertTrue(title(stream).endswith("[SPANISH]"))


class SpanishSiteTests(unittest.TestCase):
    def test_a_spanish_site_name_is_tagged_spanish(self):
        self.assertEqual(adapter["language_tags"]("Stranger Things [HDTV 1080p][Cap.501].mkv", False, False), " [SPANISH]")

    def test_other_names_are_not(self):
        for name in ("Show.S01E01.1080p.WEB-DL", "Captain.America.2011.1080p", "Cap.Ferrat.2020.1080p"):
            self.assertEqual(adapter["language_tags"](name, False, False), "", name)


class FormatTests(unittest.TestCase):
    specs = setup["format_specs"]("sonarr", 3)

    def matches(self, name, release):
        values = [s["fields"][0]["value"] if isinstance(s.get("fields"), list) else s["fields"]["value"]
                  for s in self.specs[name] if s["implementation"] == "ReleaseTitleSpecification"]
        return all(re.search(v, release, re.I) for v in values)

    def test_unverified_spanish_scores_between_original_audio_and_castilian(self):
        self.assertTrue(self.matches("Spanish unverified", "Black Mirror (S01) PHDTeam [SPANISH] [SpaUnverified]"))
        score = setup["SCORE_CASTELLANO"] + setup["SCORE_SPANISH_UNVERIFIED"] + setup["SCORE_2160P"]
        self.assertGreater(score, setup["SCORE_2160P"] + setup["SCORE_MULTI"])
        self.assertLess(score, setup["SCORE_CASTELLANO"] + setup["SCORE_CASTELLANO_EXPLICIT"])

    def test_spanish_site_names_and_castilian_tracks_count_as_explicit(self):
        for release in ("Black Mirror [HDTV 1080p][Cap.703] [SPANISH]", "Show.S06E01.2160p [SPANISH] [CASTELLANO]"):
            self.assertTrue(self.matches("Castellano (explicit)", release), release)


class WeeklyCheckTests(unittest.TestCase):
    profile = recovery["SPANISH_PROFILE"]

    def file(self, audio, formats=()):
        return {"languages": [{"name": "Spanish"}], "customFormats": [{"name": f} for f in formats],
                "mediaInfo": {"audioLanguages": audio, "audioStreamCount": len(audio.split("/"))}}

    def test_a_lone_spanish_track_among_many_languages_is_searched_again(self):
        czech = self.file("ces/deu/eng/spa/fra/hin/hun/ita/jpn/pol/por/tha/tur/ukr", ["Castellano", "1080p"])
        self.assertEqual(recovery["shortfall"](czech, self.profile), "Spanish may be Latino")

    def test_dual_audio_two_spanish_tracks_and_castilian_names_are_fine(self):
        for audio, formats in (("eng/spa", ["Castellano"]), ("spa", []),
                               ("eng/spa/spa/fre/ger/ita/por/pol/tur/jpn/eng", ["Castellano"]),
                               ("ita/eng/fre/spa/ger", ["Castellano", "Castellano (explicit)"])):
            with self.subTest(audio):
                self.assertIsNone(recovery["shortfall"](self.file(audio, formats), self.profile))


if __name__ == "__main__":
    unittest.main()
