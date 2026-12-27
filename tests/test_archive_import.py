import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("archive_import", ROOT / "scripts/archive-import.py")
archive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archive)


class ItemEpisodeTests(unittest.TestCase):
    def test_one_file_per_episode_preferring_mp4_and_the_first_item(self):
        items = {
            "namek": [{"name": "Dragón Z - 064 [TDT] [2018] [4B9451D1].ts"},
                      {"name": "Dragón Z - 064 [TDT] [2018] [4B9451D1].mp4"},
                      {"name": "Dragón Z - 064 [TDT] [2018] [4B9451D1].ia.mp4"},
                      {"name": "Dragón Z - 153 [TDT] [25-12-2013] [1312CA7E].mp4"},
                      {"name": "namek_thumb.jpg"}],
            "cell": [{"name": "Dragón Z - 153 [TDT] [25-12-2013] [AAAA0000].mp4"}],
        }
        episodes = archive.item_episodes(items)
        self.assertEqual(sorted(episodes), [64, 153])
        self.assertEqual(episodes[64][1]["name"], "Dragón Z - 064 [TDT] [2018] [4B9451D1].mp4")
        self.assertEqual(episodes[153][0], "namek")

    def test_custom_number_pattern_reads_the_file_name_only(self):
        items = {"kai": [{"name": "2011/DBZ Kai 01- Prólogo do combate.mp4"}]}
        self.assertEqual(list(archive.item_episodes(items, r"Kai (\d+)")), [1])

    def test_episode_path_matches_the_main_library(self):
        series = {"title": "Dragon Ball Z", "year": 1989, "tvdbId": 81472}
        self.assertEqual(str(archive.episode_path(series, 2, 10, ".mp4")),
                         "Dragon Ball Z (1989) [tvdbid-81472]/Season 02/Dragon Ball Z - S02E10.mp4")


class TitleTests(unittest.TestCase):
    def test_titles_from_file_names(self):
        title = archive.file_title
        self.assertEqual(title("Doraemon.ep.597-O_Deus_da_Riqueza-O_Robocoche_Caprichoso.mp4"),
                         "O Deus da Riqueza / O Robocoche Caprichoso")
        self.assertEqual(title("Doraemon.ep.599-Axenda_Perfecta-Nobita_é_Xigante.mp4"),
                         "Axenda Perfecta / Nobita é Xigante")
        self.assertEqual(title("Shin.Chan.080.-.Vanme.Da-lo.Aguinaldo,.Os.Avos.Veñen.a.Casa.(By.Exemplo99)"
                               ".[www.example.org].avi"),
                         "Vanme Da-lo Aguinaldo, Os Avos Veñen a Casa")
        self.assertIsNone(title("Doraemon.ep.001.mp4"))

    def test_nfo_escapes_the_title(self):
        nfo = archive.episode_nfo("Tom & Jerry <1>", 1, 597)
        self.assertIn("<title>Tom &amp; Jerry &lt;1&gt;</title>", nfo)
        self.assertIn("<episode>597</episode>", nfo)
        self.assertIn("<lockdata>true</lockdata>", nfo)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target = Path(tmp.name) / "Season 01" / "x.mp4"

    def fetch(self, data, status=200):
        response = mock.MagicMock(status=status)
        response.__enter__.return_value = response
        response.read.side_effect = [data, b""]
        return mock.patch.object(archive.urllib.request, "urlopen", return_value=response)

    def test_checks_md5_and_leaves_no_partial_file_when_it_is_wrong(self):
        file = {"name": "x.mp4", "size": "5", "md5": archive.hashlib.md5(b"hello").hexdigest()}
        with self.fetch(b"hellx"):
            self.assertFalse(archive.download("item", file, self.target))
        self.assertEqual(list(self.target.parent.iterdir()), [])
        with self.fetch(b"hello"):
            self.assertTrue(archive.download("item", file, self.target))
        self.assertEqual(self.target.read_bytes(), b"hello")

    def test_resumes_a_partial_download(self):
        self.target.parent.mkdir(parents=True)
        self.target.with_name("x.mp4.part").write_bytes(b"hel")
        file = {"name": "x.mp4", "size": "5", "md5": archive.hashlib.md5(b"hello").hexdigest()}
        with self.fetch(b"lo", status=206) as urlopen:
            self.assertTrue(archive.download("item", file, self.target))
        self.assertEqual(urlopen.call_args[0][0].headers["Range"], "bytes=3-")
        self.assertEqual(self.target.read_bytes(), b"hello")

    def test_complete_file_is_not_fetched_again(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"hello")
        with self.fetch(b"") as urlopen:
            self.assertTrue(archive.download("item", {"name": "x.mp4", "size": "5"}, self.target))
        urlopen.assert_not_called()


class JellyfinScanTests(unittest.TestCase):
    def test_rescans_the_library_that_holds_galego_dir(self):
        folders = [{"Name": "Anime", "ItemId": "a", "Locations": ["/srv/library/anime"]},
                   {"Name": "Galego", "ItemId": "g", "Locations": [archive.JELLYFIN_PATH]}]
        listing = mock.MagicMock()
        listing.__enter__.return_value = listing
        listing.read.return_value = archive.json.dumps(folders).encode()
        with mock.patch.object(archive, "container_ip", return_value="10.0.0.2"), \
                mock.patch.object(archive.urllib.request, "urlopen", side_effect=[listing, mock.MagicMock()]) as urlopen:
            archive.jellyfin_scan({"JELLYFIN_API_KEY": "k"})
        refresh = urlopen.call_args_list[1][0][0]
        self.assertEqual(refresh.method, "POST")
        self.assertTrue(refresh.full_url.startswith("http://10.0.0.2:8096/Items/g/Refresh?Recursive=true"))
        self.assertIn("MetadataRefreshMode=Default", refresh.full_url)
        self.assertIn('Token="k"', refresh.headers["Authorization"])


class JellyfinTitleTests(unittest.TestCase):
    def test_titles_from_nfo_files_next_to_videos(self):
        with tempfile.TemporaryDirectory() as tmp:
            season = Path(tmp) / "Shin Chan (1992) [tvdbid-79654]" / "Season 01"
            season.mkdir(parents=True)
            (season / "Shin Chan - S01E80.avi").touch()
            (season / "Shin Chan - S01E80.nfo").write_text(archive.episode_nfo("Os Avos & Eu", 1, 80))
            (season / "Shin Chan - S01E81.nfo").write_text(archive.episode_nfo("Not downloaded yet", 1, 81))
            self.assertEqual(archive.nfo_titles(Path(tmp)), {
                f"{archive.JELLYFIN_PATH}/Shin Chan (1992) [tvdbid-79654]/Season 01/Shin Chan - S01E80.avi": ("Os Avos & Eu", 1, 80)})

    def test_sets_and_locks_only_episodes_that_differ(self):
        path = f"{archive.JELLYFIN_PATH}/Shin Chan/Season 01/Shin Chan - S01E80.avi"
        items = {"e80": {"Name": "Ayudó a la señorita", "Overview": "TMDB", "LockData": False, "Genres": ["x"]},
                 "e81": {"Name": "Os Avos", "ParentIndexNumber": 1, "IndexNumber": 81, "LockData": True},
                 "dbz": {"Name": "Un misterioso guerrero", "LockData": False}}
        posted = []
        def call(method, url, body=None):
            if method == "POST":
                posted.append((url, body))
            elif url == "/Library/VirtualFolders":
                return [{"ItemId": "lib", "Locations": [archive.JELLYFIN_PATH]}]
            elif url == "/Users":
                return [{"Id": "u", "Policy": {"IsAdministrator": True}}]
            elif url.startswith("/Items?ParentId=lib"):
                return {"Items": [{"Id": "e80", "Path": path}, {"Id": "e81", "Path": path.replace("80", "81")},
                                  {"Id": "dbz", "Path": "/media/galego/Dragon Ball Z/x.mp4"}]}
            else:
                return dict(items[url.split("/")[2].split("?")[0]])
        changed = archive.jellyfin_titles(call, {path: ("Vanme Da-lo Aguinaldo", 1, 80),
                                                 path.replace("80", "81"): ("Os Avos", 1, 81)})
        self.assertEqual(changed, 1)
        self.assertEqual(posted, [("/Items/e80", {"Name": "Vanme Da-lo Aguinaldo", "Overview": "", "LockData": True,
                                                  "ParentIndexNumber": 1, "IndexNumber": 80, "Genres": ["x"]})])


class ResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.queue = Path(tmp.name) / archive.QUEUE
        self.folder = Path(tmp.name) / "Doraemon (1979) [tvdbid-252696]" / "Season 01"
        self.folder.mkdir(parents=True)
        self.entries = {"doraemon-galego": {"args": ["doraemon-galego", "--tvdb", "252696"], "title": "Doraemon",
                                            "folder": "Doraemon (1979) [tvdbid-252696]", "total": 600, "done": False}}
        self.started, self.sent = [], []

    def episodes(self, count):
        for n in range(count):
            (self.folder / f"Doraemon - S01E{n + 1:02d}.mp4").touch()
        (self.folder / "Doraemon - S01E99.mp4.part").touch()
        (self.folder / "Doraemon - S01E01.nfo").touch()

    def resume(self, now, running):
        archive.resume(self.queue, self.entries, now, lambda key: running,
                       lambda key, argv: self.started.append(argv), self.sent.append)

    def test_restarts_a_stopped_run_and_counts_only_finished_videos(self):
        self.episodes(3)
        self.resume(1000, running=False)
        self.assertEqual(self.started, [["doraemon-galego", "--tvdb", "252696"]])
        self.assertEqual([(m["title"], m["group"]) for m in self.sent], [("Restarted the Doraemon download", "log")])
        self.assertIn("at 3 of 600", self.sent[0]["message"])

    def test_warns_once_about_a_stall_and_again_only_after_progress(self):
        self.episodes(3)
        self.resume(0, running=True)
        self.resume(archive.STALL - 1, running=True)
        self.assertEqual(self.sent, [])
        self.resume(archive.STALL + 1, running=True)
        self.resume(archive.STALL + 2, running=True)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("No new episode", self.sent[0]["message"])
        self.episodes(4)
        self.resume(archive.STALL + 3, running=True)
        self.assertFalse(self.entries["doraemon-galego"]["warned"])

    def test_gives_up_after_restarts_that_bring_nothing(self):
        self.episodes(3)
        for hour in range(archive.RESTARTS + 2):
            self.resume(hour * 7200, running=False)
        self.assertEqual(len(self.started), archive.RESTARTS)
        self.assertIn("left alone", self.sent[-1]["message"])
        self.assertEqual(len(self.sent), archive.RESTARTS + 1)

    def test_done_runs_are_left_alone_and_left_out_of_the_status(self):
        self.entries["dbz"] = {"args": [], "title": "Dragon Ball Z", "folder": "x", "total": 288, "done": True}
        self.episodes(2)
        self.resume(0, running=False)
        self.assertEqual(len(self.started), 1)
        self.assertEqual(archive.status(self.queue, self.entries, lambda key: True),
                         ["Doraemon: 2 of 600 (downloading)"])

    def test_lock_and_queue(self):
        lock = archive.hold(self.queue.with_name("x.lock"))
        self.assertIsNotNone(lock)
        self.assertIsNone(archive.hold(self.queue.with_name("x.lock")))
        lock.close()
        lock = archive.hold(self.queue.with_name("x.lock"))
        self.assertIsNotNone(lock)
        lock.close()
        archive.update_queue(self.queue, lambda entries: entries.update(self.entries))
        archive.update_queue(self.queue, lambda entries: entries["doraemon-galego"].update(done=True))
        self.assertTrue(archive.json.loads(self.queue.read_text())["doraemon-galego"]["done"])


if __name__ == "__main__":
    unittest.main()
