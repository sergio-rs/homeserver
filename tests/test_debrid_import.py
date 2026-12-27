"""Manual pack imports must only pass on files Sonarr placed."""
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
importer = runpy.run_path(str(ROOT / "scripts/debrid-import.py"))


def item(name, season=3, episode_id=10, series_id=7, quality="WEBDL-1080p", rejections=()):
    return {"path": f"/downloads/{name}", "name": name, "series": {"id": series_id},
            "episodes": [{"id": episode_id, "seasonNumber": season}] if episode_id else [],
            "quality": {"quality": {"name": quality}}, "languages": [{"id": 8, "name": "Japanese"}],
            "rejections": [{"reason": r} for r in rejections]}


class ImportTests(unittest.TestCase):
    def test_arguments(self):
        self.assertEqual(importer["infohash"]("magnet:?xt=urn:btih:" + "AB" * 20 + "&dn=x"), "ab" * 20)
        self.assertEqual(importer["season_set"]("1,3-5"), {1, 3, 4, 5})
        self.assertIsNone(importer["season_set"](None))

    def test_only_files_sonarr_placed_in_the_requested_seasons_are_imported(self):
        items = [item("ok.mkv"), item("other-show.mkv", series_id=9), item("unknown.mkv", episode_id=None),
                 item("rejected.mkv", rejections=["Sample"]), item("s1.mkv", season=1, episode_id=11),
                 item("present.mkv", episode_id=12)]
        files, skipped = importer["choose"](items, 7, {3}, {12})
        self.assertEqual([(f["path"], f["episodeIds"], f["season"]) for f in files], [("/downloads/ok.mkv", [10], 3)])
        self.assertEqual([name for name, _ in skipped],
                         ["other-show.mkv", "unknown.mkv", "rejected.mkv", "s1.mkv", "present.mkv"])

    def test_pack_quality_replaces_unknown_only(self):
        pack = {"quality": {"name": "Bluray-1080p"}}
        files, _ = importer["choose"]([item("a.mkv", quality="Unknown"), item("b.mkv", episode_id=11)], 7,
                                      fallback_quality=pack)
        self.assertEqual([f["quality"]["quality"]["name"] for f in files], ["Bluray-1080p", "WEBDL-1080p"])
        files, _ = importer["choose"]([item("a.mkv")], 7, fallback_group="Anime Time")
        self.assertEqual(files[0]["releaseGroup"], "Anime Time")

    def test_season_pack_is_not_confused_with_the_complete_pack(self):
        season, complete = Path("/m/Show (Season 3 & 4)"), Path("/m/Show Complete")
        folders = [(complete, {"Show - 042.mkv", "Show - 043.mkv", "Show - 001.mkv"}),
                   (season, {"Show - 042.mkv", "Show - 043.mkv"})]
        self.assertEqual(importer["pick_folder"](folders, {"Show - 042.mkv", "Show - 043.mkv"}, "other name"), season)
        self.assertIsNone(importer["pick_folder"](folders, {"Show - 099.mkv"}, "Show Complete"))


if __name__ == "__main__":
    unittest.main()
