"""Castilian releases must reach Sonarr/Radarr readable and tagged; subtitle languages must not."""
import os
import runpy
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import patch

with mock.patch.dict(os.environ, {"MEDIA_LANGUAGE": "es", "TORRENTIO_OPTIONS": "", "TORRENTIO_SPANISH_SOURCES": "Other, dubsite"}):
    adapter = runpy.run_path(str(Path(__file__).resolve().parents[1] / "services/torznab-torrentio/app.py"))
ES, GB, MX, FR, DE, IT = "🇪🇸", "🇬🇧", "🇲🇽", "🇫🇷", "🇩🇪", "🇮🇹"


def torrentio(title, flags, infohash="a", source="DubSite"):
    return {"name": "[TB+]", "infoHash": infohash * 40,
            "title": f"{title}\n👤 5 💾 1.2 GB ⚙️ {source}\n{' / '.join(flags)}"}


class OtherLanguageTests(unittest.TestCase):
    """Any household but a Spanish one: no "Spanish first", names as they are."""
    @classmethod
    def setUpClass(cls):
        def load(env):
            with mock.patch.dict(os.environ, {"TORRENTIO_OPTIONS": "", **env}):
                return runpy.run_path(str(Path(__file__).resolve().parents[1] / "services/torznab-torrentio/app.py"))
        cls.english, cls.german, cls.own = load({"MEDIA_LANGUAGE": ""}), load({"MEDIA_LANGUAGE": "de"}), load(
            {"MEDIA_LANGUAGE": "de", "TORRENTIO_OPTIONS": "providers=mine|language=german"})

    def test_the_sources_are_torrentios_or_the_persons_and_spanish_comes_first_only_for_spanish(self):
        self.assertEqual(adapter["CONFIG"]["options"], "language=spanish|sort=qualitysize|qualityfilter=scr,cam")
        for app in (self.english, self.german):
            self.assertEqual(app["CONFIG"]["options"], "sort=qualitysize|qualityfilter=scr,cam")
        self.assertEqual(self.own["CONFIG"]["options"], "providers=mine|language=german")

    def test_no_spanish_tags_on_release_names(self):
        streams = [torrentio("Movie 2160p", [ES, GB]), torrentio("Movie.2019.1080p.LATINO", [MX], "b"),
                   torrentio("Black Mirror [HDTV 1080p][Cap.703]", [], "c")]
        with patch.dict(self.german["CONFIG"], tb_key="test", cached_only=True):
            titles = [i["title"] for i in self.german["streams_to_items"](streams)]
        self.assertEqual(titles, ["Movie 2160p", "Movie.2019.1080p.LATINO", "Black Mirror [HDTV 1080p][Cap.703]"])
        read = {"streamData": {"type": "debrid", "service": {"id": "torbox", "cached": True}, "filename": "Movie.2021.mkv",
                               "size": 1, "torrent": {"infoHash": "a" * 40},
                               "parsedFile": {"languages": ["English", "Spanish"], "mediaInfoQuality": "probe",
                                              "audioTracks": [{"lang": "Spanish", "title": "Spanish"}],
                                              "subtitleTracks": [{"lang": "Spanish"}]}}}
        self.assertEqual([i["title"] for i in self.german["aiostreams_items"]([read])], ["Movie.2021.mkv"])
        self.assertEqual([i["title"] for i in adapter["aiostreams_items"]([read])], ["Movie.2021.mkv [SPANISH] [SpaUnverified] [SubsES]"])

    def test_latin_american_spanish_gets_the_two_spanish_tags_and_nothing_of_spains(self):
        def load(env):
            with mock.patch.dict(os.environ, {"TORRENTIO_OPTIONS": "", "MEDIA_AUDIO": "", **env}):
                return runpy.run_path(str(Path(__file__).resolve().parents[1] / "services/torznab-torrentio/app.py"))
        latino = load({"MEDIA_LANGUAGE": "es-419", "TORRENTIO_SPANISH_SOURCES": "dubsite"})
        self.assertEqual(latino["CONFIG"]["options"], self.german["CONFIG"]["options"])
        streams = [torrentio("Movie 2160p", [ES, GB]), torrentio("Movie.2019.1080p.WEB-DL", [MX], "b")]
        with patch.dict(latino["CONFIG"], tb_key="test", cached_only=True):
            self.assertEqual([i["title"] for i in latino["streams_to_items"](streams)],
                             ["Movie 2160p [SPANISH]", "Movie.2019.1080p.WEB-DL [LATINO]"])
        read = {"streamData": {"type": "debrid", "service": {"id": "torbox", "cached": True}, "filename": "Movie.2021.mkv",
                               "size": 1, "torrent": {"infoHash": "a" * 40},
                               "parsedFile": {"languages": ["English", "Spanish"], "mediaInfoQuality": "probe",
                                              "audioTracks": [{"lang": "Spanish", "title": "Español (Latinoamérica)"}],
                                              "subtitleTracks": [{"lang": "Spanish"}]}}}
        self.assertEqual([i["title"] for i in latino["aiostreams_items"]([read])], ["Movie.2021.mkv [LATINO]"])
        # Spanish watched in the original audio: the plain profile scores no language, so no tags and no Spanish sites.
        original = load({"MEDIA_LANGUAGE": "es", "MEDIA_AUDIO": "original"})
        self.assertEqual(original["CONFIG"]["options"], self.german["CONFIG"]["options"])
        with patch.dict(original["CONFIG"], tb_key="test", cached_only=True):
            self.assertEqual([i["title"] for i in original["streams_to_items"](streams)], ["Movie 2160p", "Movie.2019.1080p.WEB-DL"])

    def test_tmdb_is_asked_by_its_own_names_for_the_variants(self):
        asked = []
        patches = dict(fetch_json=lambda url, **kwargs: {"meta": {"name": "Dark", "moviedb_id": 70523}},
                       app_json=lambda url, key: asked.append(url.rsplit("=", 1)[1]) or {}, library_series=lambda imdb: None)
        for code in ("es-419", "pt-BR", "zh", "ja"):
            with mock.patch.dict(os.environ, {"MEDIA_LANGUAGE": code}):
                app = runpy.run_path(str(Path(__file__).resolve().parents[1] / "services/torznab-torrentio/app.py"))
            with patch.dict(app["title_names"].__globals__, patches), patch.dict(app["CONFIG"], seerr_key="k"):
                app["title_names"]("series", "tt5753856")
        self.assertEqual(asked, ["es-MX", "pt-BR", "zh-CN", "ja"])
        # TMDB takes two letters, or two letters and a country: every language's lookup is one of those.
        languages = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/language.py"))["ROWS"]
        for code in languages:
            self.assertRegex(app["TMDB_LANGUAGE"].get(code.lower(), code.lower()), r"^[a-z]{2}(-[A-Z]{2})?$")

    def test_titles_are_looked_up_in_the_households_language(self):
        asked = []
        patches = dict(fetch_json=lambda url, **kwargs: {"meta": {"name": "Dark", "moviedb_id": 70523}},
                       app_json=lambda url, key: asked.append(url) or {}, library_series=lambda imdb: None)
        for app in (self.german, adapter):
            with patch.dict(app["title_names"].__globals__, patches), patch.dict(app["CONFIG"], seerr_key="k"):
                app["title_names"]("series", "tt5753856")
        self.assertEqual(asked, ["http://seerr:5055/api/v1/tv/70523?language=de", "http://seerr:5055/api/v1/tv/70523?language=es"])


class TorrentioLanguageTests(unittest.TestCase):
    def titles(self, streams, **kwargs):
        with patch.dict(adapter["CONFIG"], tb_key="test", cached_only=True):
            return [i["title"] for i in adapter["streams_to_items"](streams, **kwargs)]

    def test_short_flag_list_is_the_audio(self):
        self.assertEqual(self.titles([torrentio("Movie 2160p", [ES, GB])]), ["Movie 2160p [SPANISH]"])

    def test_spain_flag_from_other_sources_needs_the_name_to_back_it(self):
        # One tracker's copy of FLUX's English-only file came flagged English / Spain.
        flux = "The Office US S09E12 Customer Loyalty 1080p Extended Cut AMZN WEB-DL DDP5 1"
        self.assertEqual(self.titles([torrentio(flux, [GB, ES], source="OpenTracker")]), [flux])
        for name in ("Show.S01E01.1080p.WEB-DL.DUAL", "Show S01E01 1080p MULTi", "Show S01E01 1080p Castellano"):
            self.assertEqual(self.titles([torrentio(name, [GB, ES], source="OpenTracker")]), [name + " [SPANISH]"])

    def test_with_no_spanish_source_named_every_spain_flag_needs_the_name(self):
        with mock.patch.dict(os.environ, {"MEDIA_LANGUAGE": "es", "MEDIA_AUDIO": ""}):
            os.environ.pop("TORRENTIO_SPANISH_SOURCES", None)
            unset = runpy.run_path(str(Path(__file__).resolve().parents[1] / "services/torznab-torrentio/app.py"))
        self.assertEqual(unset["CONFIG"]["spanish_sources"], set())
        with patch.dict(unset["CONFIG"], tb_key="test", cached_only=True):
            titles = [i["title"] for i in unset["streams_to_items"](
                [torrentio("Movie 2160p", [ES, GB]), torrentio("Movie 2160p Castellano", [ES, GB], "b")])]
        self.assertEqual(titles, ["Movie 2160p", "Movie 2160p Castellano [SPANISH]"])

    def test_long_flag_list_is_subtitles_unless_the_name_says_spanish(self):
        subs = [GB, IT, ES, FR, DE, MX]
        self.assertEqual(self.titles([torrentio("Show S09E01 1080p WEB H264-SYLiX", subs)]),
                         ["Show S09E01 1080p WEB H264-SYLiX"])
        self.assertEqual(self.titles([torrentio("Show 1080p English French Spanish German", subs[:5])]),
                         ["Show 1080p English French Spanish German [SPANISH]"])

    def test_series_searches_tag_spanish_unless_sonarr_says_anime(self):
        library = [{"imdbId": "tt1", "title": "Show (2013)", "seriesType": "standard"},
                   {"imdbId": "tt2", "title": "Anime", "seriesType": "anime"}]
        streams = [torrentio("Show S01E01", [ES])]
        params = {"t": "tvsearch", "cat": "5070,5000", "season": "1", "ep": "1"}
        with patch.dict(adapter["CONFIG"], sonarr_key="k", tb_key="test", cached_only=True), \
                patch.dict(adapter["search"].__globals__, sonarr_json=lambda path: library,
                           torrentio_streams=lambda kind, stream_id: streams, episode_numbering=lambda imdb: {}):
            standard, _ = adapter["search"](dict(params, imdbid="tt1"))
            anime, _ = adapter["search"](dict(params, imdbid="tt2"))
        self.assertEqual(standard[0]["title"], "Show S01E01 [SPANISH]")
        self.assertNotIn("SPANISH", anime[0]["title"])


NAMES = {"gameofthrones", "juegodetronos"}


class ForArrsTests(unittest.TestCase):
    def for_arrs(self, titles, series_type="standard", items=None):
        items = items or [{"title": t, "infohash": "a" * 40, "size": 1, "seeders": 1000} for t in titles]
        series = {"title": "Game of Thrones (2011)", "tvdbId": 121361, "seriesType": series_type}
        with patch.dict(adapter["for_arrs"].__globals__, title_names=lambda kind, imdb: NAMES,
                        library_series=lambda imdb: series, episode_numbering=lambda imdb: {}):
            return adapter["for_arrs"](items, {"t": "tvsearch", "imdbid": "0944947", "season": "1"})

    def test_spanish_site_series_names_are_rewritten_for_sonarr(self):
        items = self.for_arrs([
            "Juego De Tronos - Temporada 1 [HDTV 720p][Cap.101_110][AC3 5.1 Castellano] [SPANISH]",
            "Juego de tronos Temporada 1 completa [BDremux 1080p]",
            "Juego De Tronos - Temp.1 [HDTV][Cap.101]",
            "Juego de Tronos 1ª Temporada [BluRay] [720p]",
            # Another show listed under the same id keeps its name.
            "Juego de tronos El Anime - Temporada 1 [Cap.101]",
            "Show.S01E01.Temporada.1080p"])
        self.assertEqual([i["title"] for i in items], [
            "Game of Thrones S01E01-E10 [HDTV 720p][AC3 5.1 Castellano] [SPANISH]",
            "Game of Thrones S01 completa [BDremux 1080p]",
            "Game of Thrones S01E01 [HDTV]",
            "Game of Thrones S01 [BluRay] [720p]",
            "Juego de tronos El Anime - Temporada 1 [Cap.101]",
            "Show.S01E01.Temporada.1080p"])

    def test_whole_season_is_the_only_season_of_a_miniseries(self):
        title = "Juego de tronos Temporada completa [BDremux 1080p][DTS 5.1 Castellano]"
        series = {"title": "Game of Thrones (2011)", "tvdbId": 121361, "seriesType": "standard"}
        for seasons, expected in (([0, 1], "Game of Thrones S01 [BDremux 1080p][DTS 5.1 Castellano]"),
                                  ([0, 1, 2], title)):
            item = {"title": title, "infohash": "a" * 40, "size": 1, "seeders": 1000}
            with patch.dict(adapter["for_arrs"].__globals__, title_names=lambda kind, imdb: NAMES,
                            library_series=lambda imdb: dict(series, seasons=[{"seasonNumber": n} for n in seasons]),
                            episode_numbering=lambda imdb: {}):
                items = adapter["for_arrs"]([item], {"t": "tvsearch", "imdbid": "0944947", "season": "1"})
            self.assertEqual(items[0]["title"], expected)

    def test_anime_names_are_left_alone(self):
        title = "Juego de tronos Temporada 1 [Cap.101]"
        self.assertEqual(self.for_arrs([title], "anime")[0]["title"], title)

    def test_only_results_named_exactly_like_the_title_carry_its_ids(self):
        items = self.for_arrs(["Juego De Tronos S01E01 [HDTV] [SPANISH]",
                               "[www.site.com] Game.of.Thrones.S01E01.1080p",
                               "Game of Thrones (2011) S01 1080p",
                               "Juego de tronos El Anime S01E01",
                               "El juego de la piramide [HDTV 720p][Cap.101]"])
        ids = {"imdb": "0944947", "tvdbid": "121361"}
        self.assertEqual([i.get("ids") for i in items], [ids, ids, ids, None, None])
        self.assertIn('<torznab:attr name="tvdbid" value="121361"/>', adapter["rss"](items, 5000))

    def test_pack_of_several_seasons_is_offered_as_the_searched_season(self):
        gib = 1024 ** 3
        files = {"a" * 40: ("Juego de tronos (2011) Temporadas (1-8)", 90 * gib, [
                    ("Juego de tronos (2011) Temporadas (1-8)/Temporada 1/JDT_S01E01.mkv", 2 * gib),
                    ("Juego de tronos (2011) Temporadas (1-8)/Temporada 1/JDT_S01E02.mkv", 2 * gib),
                    ("Juego de tronos (2011) Temporadas (1-8)/Temporada 2/JDT_S02E01.mkv", 2 * gib)]),
                 "b" * 40: ("Other", 50 * gib, [("Other/Season 3/x.mkv", 2 * gib)])}
        items = [{"title": "Juego de tronos (2011) Temporadas (1-8) 1080p (Castellano) [SPANISH]",
                  "infohash": "a" * 40, "size": 90 * gib, "seeders": 1000},
                 {"title": "Game of Thrones S01-S08 1080p", "infohash": "b" * 40, "size": 50 * gib, "seeders": 1000},
                 {"title": "Game of Thrones S01-S08 720p", "infohash": "c" * 40, "size": 40 * gib, "seeders": 1000}]
        with patch.dict(adapter["CONFIG"], tb_key="test"), \
                patch.dict(adapter["season_of_pack"].__globals__, torbox_files=lambda hashes: files):
            items = self.for_arrs([], items=items)
        self.assertEqual([(i["title"], i["size"] // gib) for i in items], [
            ("Game of Thrones S01 1080p (Castellano) [SPANISH]", 4),
            ("Game of Thrones S01-S08 1080p", 50),  # no season 1 inside
            ("Game of Thrones S01-S08 720p", 40)])  # not on TorBox: no file list
        self.assertEqual(adapter["video_season"]("Pack/Season 05/Show_S05E01_x.mkv"), 5)
        self.assertEqual(adapter["video_season"]("Pack S01-S07/episode.mkv"), None)

    def test_torrentio_packs_are_sized_by_their_episodes_on_season_searches(self):
        gib = 1024 ** 3
        titles = [("Game of Thrones S01E01-E10 [BluRay Rip 1080p] [SPANISH]", True, 15),
                  ("Game of Thrones S01 1080p BluRay", True, 15),
                  ("Game of Thrones S01 1080p WEB", False, 1),  # the torrent's own size
                  ("Game of Thrones S01E03 1080p", True, 1),  # one episode in a folder
                  ("Game of Thrones S01-S08 1080p", True, 1)]  # not one season
        series = {"title": "Game of Thrones (2011)", "tvdbId": 121361, "seriesType": "standard",
                  "seasons": [{"seasonNumber": 1, "statistics": {"totalEpisodeCount": 10}}]}
        for params, full in (({"season": "1"}, True), ({"season": "1", "ep": "3"}, False)):
            items = [{"title": t, "infohash": str(i) * 40, "size": 1 * gib + gib // 2, "seeders": 1, "one_file": f}
                     for i, (t, f, _) in enumerate(titles)]
            with patch.dict(adapter["for_arrs"].__globals__, title_names=lambda kind, imdb: NAMES,
                            library_series=lambda imdb: series, episode_numbering=lambda imdb: {}):
                items = adapter["for_arrs"](items, {"t": "tvsearch", "imdbid": "0944947", **params})
            self.assertEqual([i["size"] / (gib * 1.5) for i in items],
                             [m if full else 1 for m in (10, 10, 1, 1, 1)])

    def test_a_several_season_pack_keeps_the_size_of_its_season_files(self):
        gib = 1024 ** 3
        files = {"a" * 40: ("Pack", 90 * gib, [("Pack/Temporada 1/JDT_S01E01.mkv", 2 * gib),
                                               ("Pack/Temporada 1/JDT_S01E02.mkv", 2 * gib)])}
        series = {"title": "Game of Thrones (2011)", "tvdbId": 121361, "seriesType": "standard",
                  "seasons": [{"seasonNumber": 1, "statistics": {"totalEpisodeCount": 10}}]}
        item = {"title": "Game of Thrones S01-S08 1080p", "infohash": "a" * 40, "size": 2 * gib, "seeders": 1,
                "one_file": True}
        with patch.dict(adapter["CONFIG"], tb_key="test"), \
                patch.dict(adapter["for_arrs"].__globals__, title_names=lambda kind, imdb: NAMES,
                           library_series=lambda imdb: series, episode_numbering=lambda imdb: {},
                           torbox_files=lambda hashes: files):
            items = adapter["for_arrs"]([item], {"t": "tvsearch", "imdbid": "0944947", "season": "1"})
        self.assertEqual([(i["title"], i["size"]) for i in items], [("Game of Thrones S01 1080p", 4 * gib)])

    def test_torrentio_says_when_its_size_is_one_file_of_a_pack(self):
        h = "a" * 40
        pack = {"title": "Show S01 1080p\nShow.S01E01.mkv\n\U0001F464 6 \U0001F4BE 1.5 GB", "infoHash": h}
        whole = {"title": "Show S01 1080p\n\U0001F464 6 \U0001F4BE 15 GB", "infoHash": "b" * 40}
        with patch.dict(adapter["CONFIG"], rd_key="", tb_key=""):
            items = adapter["streams_to_items"]([pack, whole])
        self.assertEqual([i["one_file"] for i in items], [True, False])

    def test_spanish_title_comes_from_seerr_without_accents(self):
        def app_json(url, key):
            return {"name": "Juego de tronos", "originalName": "Game of Thrones"}
        with patch.dict(adapter["CONFIG"], seerr_key="k", sonarr_key=""), \
                patch.dict(adapter["title_names"].__globals__, app_json=app_json,
                           fetch_json=lambda url: {"meta": {"name": "Game of Thrones", "moviedb_id": 1399}}):
            names = adapter["title_names"]("series", "tt0944947")
        self.assertEqual(names, NAMES)
        self.assertTrue(adapter["belongs"]("Juego De Trónos - Temporada 1", names))
        self.assertTrue(adapter["belongs"]("Game & Thrones S01", {"gameandthrones"}))


class NumberingTests(unittest.TestCase):
    """Money Heist: TVDB 15/16/10 episodes, IMDb (Netflix parts) 13/9/8/8/10."""
    def numbering(self):
        tvdb = ([{"seasonNumber": 1, "episodeNumber": e, "airDate": f"2017-05-{e:02}"} for e in range(1, 16)]
                + [{"seasonNumber": 2, "episodeNumber": e, "airDate": "2019-07-19" if e <= 8 else "2020-04-03"}
                   for e in range(1, 17)]
                + [{"seasonNumber": 0, "episodeNumber": 1, "airDate": "2019-07-19"}])
        imdb = ([{"season": 1, "episode": e, "released": "2017-12-20T00:00:00.000Z"} for e in range(1, 14)]
                + [{"season": 3, "episode": e, "released": "2019-07-19T07:00:00.000Z"} for e in range(1, 9)]
                + [{"season": 4, "episode": e, "released": "2020-04-02T07:00:00.000Z"} for e in range(1, 9)])
        with patch.dict(adapter["episode_numbering"].__globals__,
                        library_series=lambda imdb: {"id": 6},
                        sonarr_json=lambda path: tvdb,
                        fetch_json=lambda url: {"meta": {"videos": imdb}}):
            return adapter["episode_numbering"]("tt6468322")

    def test_episodes_released_together_are_paired_in_order(self):
        numbering = self.numbering()
        self.assertEqual(numbering[(2, 1)], (3, 1))
        self.assertEqual(numbering[(2, 9)], (4, 1))  # a day apart
        self.assertEqual(numbering[(2, 16)], (4, 8))
        self.assertNotIn((1, 1), numbering)  # aired weekly on TVDB, all at once on IMDb: unpaired

    def test_results_are_renamed_to_sonarr_numbers(self):
        numbering = self.numbering()
        renumber = lambda title, numbering, asked: adapter["renumber"](title, numbering, asked, {0, 1, 2, 3})
        asked = ((2, 10), (4, 2))
        self.assertEqual(renumber("Money.Heist.S04E02.1080p", numbering, asked), "Money.Heist.S02E10.1080p")
        self.assertEqual(renumber("Money.Heist.S04.1080p", numbering, asked), "Money.Heist.S02E09-E16.1080p")
        # Already in Sonarr's numbers, or another episode: unchanged.
        self.assertEqual(renumber("La Casa De Papel S02E10", numbering, asked), "La Casa De Papel S02E10")
        self.assertEqual(renumber("Money.Heist.S04E03", numbering, asked), "Money.Heist.S04E03")
        # "S02"/"S03" exist on both sides: Part 3 for some groups, TVDB's own season for others.
        self.assertEqual(renumber("Money.Heist.S03.2160p", numbering, ((2, 1), (3, 1))), "Money.Heist.S03.2160p")
        self.assertEqual(renumber("Money.Heist.S03E02", numbering, ((2, 2), (3, 2))), "Money.Heist.S03E02")
        self.assertEqual(renumber("Show.S01E01", {}, ((1, 1), (1, 1))), "Show.S01E01")


class AIOStreamsPrivateTests(unittest.TestCase):
    def test_private_torrent_cached_on_torbox_is_offered(self):
        stream = {"streamData": {
            "type": "debrid", "service": {"id": "torbox", "cached": True},
            "torrent": {"infoHash": "a" * 40, "private": True}, "filename": "Show.S01E01.mkv",
            "size": 1, "parsedFile": {"languages": []}}}
        self.assertEqual(len(adapter["aiostreams_items"]([stream])), 1)
        stream["streamData"]["service"]["id"] = "realdebrid"
        self.assertEqual(adapter["aiostreams_items"]([stream]), [])


if __name__ == "__main__":
    unittest.main()
