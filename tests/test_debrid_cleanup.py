"""scripts/debrid-cleanup.py: delete only the debrid torrents nothing in the library uses, matched exactly."""
import runpy
import unittest
from pathlib import Path

cleanup = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/debrid-cleanup.py"))
NOW = 1_800_000_000
OLD = NOW - 30 * 86400


def torrent(id, name, hash, added=OLD, size=1):
    return {"id": id, "name": name, "hash": hash, "added": added, "size": size}


class PlanTests(unittest.TestCase):
    plan = staticmethod(cleanup["plan"])

    def test_deletes_unused_exact_matches_and_keeps_the_rest(self):
        folders = ["Used pack", "Old pack", "Fresh pack", "Queued pack", "Renamed", "Same hash"]
        torbox = [torrent(1, "Used pack", "AA"), torrent(2, "Old pack", "BB"), torrent(3, "Fresh pack", "CC", NOW - 3600),
                  torrent(4, "Queued pack", "DD")]
        realdebrid = [torrent("R1", "Old pack", "bb"), torrent("R2", "Same hash", "aa"), torrent("R3", "Elsewhere", "EE")]
        deletions, kept = self.plan(folders, {"Used pack"}, torbox, realdebrid, managed={"bb": {"Old pack"}}, queued={"dd"}, now=NOW)
        self.assertEqual([(d["provider"], d["id"], d["decypharr"]) for d in deletions],
                         [("TorBox", 2, True), ("Real-Debrid", "R1", True)])
        self.assertEqual(kept, {"recent": ["Fresh pack"], "unmatched": ["Renamed"]})

    def test_a_torrent_shown_twice_is_kept_when_either_name_is_used(self):
        """A torrent with a used folder (its original name) and an unused one (TorBox's
        shortened name): deleting by the unused one would delete the torrent behind both."""
        folders = ["www.UIndex.org    -    Sunny S17E03 1080p AMZN WEB-DL-FLUX", "Sunny S17E03 1080p AM"]
        torbox = [torrent(1, "Sunny S17E03 1080p AM", "a5ace")]
        managed = {"a5ace": {"Sunny S17E03 1080p AM", "www.UIndex.org    -    Sunny S17E03 1080p AMZN WEB-DL-FLUX"}}
        deletions, _ = self.plan(folders, {folders[0]}, torbox, [], managed, set(), NOW)
        self.assertEqual(deletions, [])

    def test_a_torrent_named_by_its_hash_is_found_through_decypharr(self):
        """TorBox lists some torrents by their hash; only Decypharr knows the name."""
        folders = ["Fallout [4k 2160p][Cap.206]", "Fallout [4k 2160p][Cap.207]"]
        torbox = [torrent(1, "41116043", "41116043"), torrent(2, "5f1da481", "5f1da481")]
        managed = {"41116043": {"Fallout [4k 2160p][Cap.206]"}, "5f1da481": {"Fallout [4k 2160p][Cap.207]"}}
        deletions, kept = self.plan(folders, {folders[1]}, torbox, [], managed, set(), NOW)
        self.assertEqual([d["id"] for d in deletions], [1])
        self.assertEqual(kept["unmatched"], [])

    def test_torbox_file_folders_and_real_debrid_names_with_an_extension_match(self):
        folders = ["Fallout [Cap.206]", "Black Mirror [Cap.103]", "Used [Cap.1]"]
        torbox = [dict(torrent(1, "41116043", "41116043"), folders={"Fallout [Cap.206]"}),
                  dict(torrent(2, "9999", "9999"), folders={"Used [Cap.1]"})]
        realdebrid = [torrent("R1", "Black Mirror [Cap.103].avi", "77")]
        deletions, kept = self.plan(folders, {"Used [Cap.1]"}, torbox, realdebrid, {}, set(), NOW)
        self.assertEqual([d["id"] for d in deletions], [1, "R1"])
        self.assertEqual(kept["unmatched"], [])

    def test_a_cut_short_name_matches_only_with_the_same_size(self):
        folders = ["1917 (2019) [PROPER][UHDRemux 2160p HEVC DV-HDR10+ ES DD+ 7.1 - TrueHD Atmos]",
                   "1917 (2019) [PROPER][UHDRemux 2160p HEVC DV-HDR10+ ES DD+ 7.1 - other cut]"]
        realdebrid = [torrent("R1", "1917 (2019) [PROPER][UHDRemux 2160p HEVC DV-HDR10+ ES DD+ 7.", "11", size=500)]
        sizes = {folders[0]: 500, folders[1]: 400}
        deletions, kept = self.plan(folders, set(), [], realdebrid, {}, set(), NOW, size_of=sizes.get)
        self.assertEqual([d["id"] for d in deletions], ["R1"])
        self.assertEqual(kept["unmatched"], [folders[1]])
        deletions, _ = self.plan(folders, {folders[0]}, [], realdebrid, {}, set(), NOW, size_of=sizes.get)
        self.assertEqual(deletions, [])

    def test_a_torrent_the_size_of_a_used_folder_stays(self):
        """Real-Debrid can list a torrent under another name than the library's folder for it."""
        folders = ["Naoki Urasawa's Monster (2004-2005) BD-Remux 1080P ENG", "MONSTER (2004) [GBR] [BD-Remux] [1080p] B00BA"]
        realdebrid = [torrent("R1", folders[1], "11", size=900), torrent("R2", folders[0], "11", size=900)]
        sizes = {folders[0]: 900, folders[1]: 900}
        deletions, _ = self.plan(folders, {folders[0]}, [], realdebrid, {}, set(), NOW, size_of=sizes.get)
        self.assertEqual(deletions, [])

    def test_decypharrs_folder_hashes_match_exactly(self):
        """A Real-Debrid torrent whose name has nothing in common with its folder, and one whose other
        folder is used."""
        folders = ["Pretty name", "Used name", "Spare name"]
        realdebrid = [torrent("R1", "x1", "aa"), torrent("R2", "x2", "bb")]
        shown = {"aa": {"Pretty name"}, "bb": {"Used name", "Spare name"}}
        deletions, kept = self.plan(folders, {"Used name"}, [], realdebrid, {}, set(), NOW, shown=shown)
        self.assertEqual([d["id"] for d in deletions], ["R1"])
        self.assertEqual(kept["unmatched"], [])

    def test_folders_of_a_torbox_torrent(self):
        files = [{"name": "Pack/a.mkv"}, {"name": "Pack/b.url"}]
        self.assertEqual(cleanup["folders_of"](files), {"Pack"})
        self.assertEqual(cleanup["folders_of"]([{"name": "Movie.2019.mkv"}]), {"Movie.2019.mkv", "Movie.2019"})


class HelperTests(unittest.TestCase):
    def test_used_folders_are_link_targets_in_the_mount(self):
        tree = [("/lib", ["link-folder"], ["a.mkv", "local.mkv", "plain"])]
        links = {"/lib/a.mkv": "/mnt/__all__/Pack/a.mkv", "/lib/link-folder": "/mnt/__all__/Whole",
                 "/lib/local.mkv": "/media/local.mkv"}

        def readlink(path):
            if path not in links:
                raise OSError("not a link")
            return links[path]
        self.assertEqual(cleanup["used_folders"]("/lib", "/mnt", walk=lambda top: tree, readlink=readlink),
                         {"Pack", "Whole"})

    def test_added_reads_both_providers_dates(self):
        self.assertEqual(cleanup["added"]("2026-11-12T21:16:26Z"), cleanup["added"]("2026-11-12T21:16:26.000Z"))
        self.assertEqual(cleanup["added"](None), 0)
