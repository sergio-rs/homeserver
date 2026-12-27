"""What scripts/jellyfin-metadata.py asks of each library."""
import runpy
import unittest
from pathlib import Path

script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/jellyfin-metadata.py"))


class EpisodeSourcesTests(unittest.TestCase):
    def test_anime_asks_tvdb_first_and_series_tmdb_first(self):
        self.assertEqual(script["EPISODE_SOURCES"]["Anime"][0], "TheTVDB")
        self.assertEqual(script["EPISODE_SOURCES"]["Series"][:2], ["TheMovieDb", "TheTVDB"])
        self.assertNotIn("Galego", script["EPISODE_SOURCES"])

    def test_adds_episode_options_and_keeps_the_rest(self):
        options = {"PreferredMetadataLanguage": "es", "TypeOptions": [{"Type": "Series"}]}
        changed = script["with_episode_sources"](options, ["TheTVDB"])
        self.assertEqual(changed["PreferredMetadataLanguage"], "es")
        self.assertEqual([t["Type"] for t in changed["TypeOptions"]], ["Series", "Episode"])
        self.assertEqual(changed["TypeOptions"][1]["MetadataFetcherOrder"], ["TheTVDB"])
        self.assertTrue(changed["TypeOptions"][1]["ImageFetchers"])  # Empty would turn images off.

    def test_nothing_to_do_when_set(self):
        options = script["with_episode_sources"]({}, ["TheTVDB"])
        self.assertIsNone(script["with_episode_sources"](options, ["TheTVDB"]))

    def test_replaces_another_order(self):
        options = script["with_episode_sources"]({}, ["TheMovieDb"])
        changed = script["with_episode_sources"](options, ["TheTVDB"])
        self.assertEqual(len(changed["TypeOptions"]), 1)
        self.assertEqual(changed["TypeOptions"][0]["MetadataFetcherOrder"], ["TheTVDB"])
