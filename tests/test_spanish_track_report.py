"""The list of what to listen to: Spanish tracks that don't say Castilian."""
import contextlib
import io
import os
import runpy
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
with contextlib.redirect_stdout(io.StringIO()), mock.patch.dict(os.environ, {"MEDIA_LANGUAGE": "es"}):
    tracks = runpy.run_path(str(ROOT / "scripts/spanish-tracks.py"))
recovery, report = tracks["recovery"], tracks["report"]
verdict = recovery["track_verdict"]
LATINO, UNSAID, UNTAGGED = tracks["FIELDS"]
adapter = runpy.run_path(str(ROOT / "services/torznab-torrentio/app.py"))


def audio(*pairs):
    return [{"Type": "Audio", "Language": language, "Title": title} for language, title in pairs]


class VerdictTests(unittest.TestCase):
    def test_a_track_that_says_spain_settles_it(self):
        self.assertIsNone(verdict(audio(("spa", "Spanish (Latin America)"), ("spa", "Spanish (Spain)"))))
        self.assertIsNone(verdict(audio(("spa", "Castellano"), ("spa", "Latino"))))

    def test_only_latino_tracks_are_latino_whatever_the_release_says(self):
        self.assertEqual(verdict(audio(("eng", "English"), ("spa", "Español (Latinoamérica)"))), LATINO)
        self.assertEqual(verdict(audio(("spa", "Latino")), named_castilian=True), LATINO)

    def test_a_bare_spanish_track_is_unsaid_unless_the_release_says_castellano(self):
        self.assertEqual(verdict(audio(("spa", None), ("eng", None))), UNSAID)
        self.assertEqual(verdict(audio(("spa", "Latino"), ("spa", "Spanish"))), UNSAID)
        self.assertIsNone(verdict(audio(("spa", "Español AC3 5.1")), named_castilian=True))

    def test_tracks_with_no_language_may_be_the_spanish_one(self):
        self.assertEqual(verdict(audio((None, None), ("eng", None))), UNTAGGED)
        self.assertIsNone(verdict(audio((None, None)), named_castilian=True))

    def test_no_spanish_at_all_is_not_for_listening(self):
        self.assertIsNone(verdict(audio(("eng", "English"), ("fre", None))))
        self.assertIsNone(verdict([{"Type": "Subtitle", "Language": "spa", "Title": "Forced"}]))


class LatinoSearchTests(unittest.TestCase):
    """Rick and Morty S08 and The Boys S05 had only Latino tracks and every audio check passed them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = recovery["State"](Path(self.tmp.name) / "recovery.json")
        self.streams = {"a.mkv": audio(("spa", "Español (Latinoamérica)")), "b.mkv": audio(("spa", "Latino")),
                        "c.mkv": audio(("spa", "Spanish (Spain)")), "f.mkv": audio(("spa", "Latino")),
                        "anime.mkv": audio(("spa", "Latino")), "u.mkv": audio(("spa", None)), "t.mkv": audio((None, None))}
        spanish, anime = recovery["SPANISH_PROFILE"], recovery["ANIME_PROFILE"]
        def episode(ident, name, profile=spanish):
            return {"id": "9:8", "seriesId": 9, "season": 8, "label": "Rick season 8", "profile": profile,
                    "file": {"id": ident, "path": f"/srv/library/series/{name}"}}
        self.files = {"sonarr": [episode(1, "a.mkv"), episode(2, "b.mkv"), episode(3, "c.mkv"),
                                 episode(4, "anime.mkv", anime)],
                      "radarr": [{"id": 7, "label": "Film (2020)", "profile": spanish,
                                  "file": {"id": 70, "path": "/srv/library/movies/f.mkv"}}]}
        self.commands = []

    def call(self, path, body=None, method=None):
        if body is not None:
            self.commands.append(body)
            return {"id": 5}
        if path.startswith("history/since"):
            return [{"sourceTitle": "x", "data": {}}]
        if path.startswith("episode?"):
            return [{"id": 100 + n, "episodeFileId": n} for n in (1, 2, 3, 4)]
        return {"records": []} if path.startswith("queue") else []

    def jellyfin(self, path):
        if path == "Library/VirtualFolders":
            return [{"Name": "Series", "ItemId": "s", "Locations": ["/media/series", "/srv/library/series"]},
                    {"Name": "Anime", "ItemId": "x", "Locations": ["/media/anime"]}]
        if "ParentId=x" in path:
            raise AssertionError("anime is not read")
        return {"Items": [{"Path": f"/j/{name}", "MediaStreams": streams} for name, streams in self.streams.items()]}

    def tick(self, now):
        with contextlib.redirect_stdout(io.StringIO()):
            return recovery["latino_tick"](self.state, self.jellyfin, {"sonarr": self.call, "radarr": self.call},
                                           self.files, now)

    def test_latino_only_files_are_searched_by_episode_and_films_by_id(self):
        self.assertEqual(self.tick(1000), 2)
        self.assertEqual(self.commands, [{"name": "EpisodeSearch", "episodeIds": [101, 102]},
                                         {"name": "MoviesSearch", "movieIds": [7]}])
        self.assertEqual(self.state.data["latino"]["unsaid"], [1, 1])

    def test_a_day_between_looks_a_week_between_searches_and_four_at_most(self):
        day = 86400
        self.tick(0)
        self.assertEqual(self.tick(100), 0)
        self.assertEqual(self.tick(day), 0)  # looked again; not due
        for week in (1, 2, 3):
            self.assertEqual(self.tick(week * 7 * day + day * week), 2)
        self.assertEqual(self.tick(30 * 7 * day), 0)
        self.assertEqual(self.state.data["latino"]["jobs"]["a.mkv"]["searches"], 4)

    def test_a_replaced_file_is_forgotten(self):
        self.tick(0)
        del self.streams["a.mkv"]
        self.tick(86400)
        self.assertNotIn("a.mkv", self.state.data["latino"]["jobs"])

    def test_the_same_patterns_as_the_adapter(self):
        self.assertEqual(recovery["CASTILIAN_TRACK"].pattern, adapter["CASTILIAN_TRACK"].pattern)
        self.assertEqual(recovery["LATINO_TRACK"].pattern, adapter["LATINO_TRACK"].pattern)


class ReportTests(unittest.TestCase):
    def test_episodes_group_by_season_and_films_stand_alone(self):
        def episode(number, name=""):
            return {"Type": "Episode", "SeriesName": "The Boys", "ParentIndexNumber": 5, "IndexNumber": number,
                    "Path": f"/srv/library/series/{name or number}.mkv", "MediaStreams": audio(("spa", "Latino"))}
        film = {"Type": "Movie", "Name": "Alien", "Path": "/m/alien.mkv", "MediaStreams": audio(("spa", None))}
        told = {"Type": "Movie", "Name": "Heat", "Path": "/m/heat.mkv", "MediaStreams": audio(("spa", None))}
        self.assertEqual(report([episode(1), episode(2), film, told], {"heat.mkv"}), [
            f"{LATINO} (2):", "- The Boys, S05 (2)", f"{UNSAID} (1):", "- Alien (1)"])


class LibraryFolderTests(unittest.TestCase):
    def test_libraries_are_picked_by_folder_not_by_their_name(self):
        # The films library is "Películas" here: by name, the track check never read a film.
        def jellyfin(path):
            if path == "Library/VirtualFolders":
                return [{"Name": "Películas", "ItemId": "m", "Locations": ["/media/movies", "/srv/library/movies"]},
                        {"Name": "Anime", "ItemId": "a", "Locations": ["/media/anime"]}]
            if "ParentId=a" in path:
                raise AssertionError("anime is not read")
            return {"Items": [{"Path": "/j/Film.mkv"}]}
        self.assertEqual(list(recovery["library_tracks"](jellyfin)), [{"Path": "/j/Film.mkv"}])


if __name__ == "__main__":
    unittest.main()
