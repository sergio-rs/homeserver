import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("emule_import", ROOT / "scripts/emule-import.py")
emule = importlib.util.module_from_spec(spec)
spec.loader.exec_module(emule)

DB = ("ed2k://|file|Dragon%20Ball%20001%20%5B1280x960%5D%20(Galego,%20espa%C3%B1ol,%20catal%C3%A1n)%20"
      "por%20exemplo99.mkv|422900634|0BA4E9EB4FD19AF207874A8C0D871363|h=7EZ5DDBFA|/")
OTHER = ("ed2k://|file|(XMP).Dragon.Ball.cap.001.(gallego,japones).by.outronome.ogm|202163884|"
         "44444444444444444444444444444444|/")
GT_V1 = "ed2k://|file|Dragon Ball GT 01 [1280x960] por exemplo99.mkv|1|11111111111111111111111111111111|/"
GT_V2 = "ed2k://|file|Dragon Ball GT 01 [1280x960] por exemplo99 V2.mkv|2|22222222222222222222222222222222|/"


class RunningTests(unittest.TestCase):
    def test_running_only_when_docker_says_so(self):
        class Result:
            def __init__(self, code, out):
                self.returncode, self.stdout = code, out
        self.assertTrue(emule.running(lambda *a, **k: Result(0, "true\n")))
        self.assertFalse(emule.running(lambda *a, **k: Result(0, "false\n")))
        self.assertFalse(emule.running(lambda *a, **k: Result(1, "")))  # no such container


class LinkTests(unittest.TestCase):
    def test_links_are_read_from_a_forum_page(self):
        links = emule.parse_links(f'<a href="{DB}">x</a> text {OTHER}<br>')
        self.assertEqual([l["hash"] for l in links],
                         ["0BA4E9EB4FD19AF207874A8C0D871363", "44444444444444444444444444444444"])
        self.assertEqual(links[0]["name"],
                         "Dragon Ball 001 [1280x960] (Galego, español, catalán) por exemplo99.mkv")
        self.assertEqual(links[0]["size"], 422900634)
        self.assertEqual(links[0]["link"], DB)

    def test_episode_number_skips_the_resolution(self):
        episodes = emule.link_episodes(emule.parse_links(DB + "\n" + OTHER), match="exemplo99")
        self.assertEqual(list(episodes), [1])
        self.assertTrue(episodes[1]["name"].endswith("exemplo99.mkv"))

    def test_highest_version_wins(self):
        for text in (GT_V1 + "\n" + GT_V2, GT_V2 + "\n" + GT_V1):
            self.assertEqual(emule.link_episodes(emule.parse_links(text))[1]["size"], 2)

    def test_only_video_files(self):
        bad = "ed2k://|file|Dragon Ball 002.exe|1|33333333333333333333333333333333|/"
        self.assertEqual(emule.link_episodes(emule.parse_links(bad)), {})

    def test_episode_range(self):
        self.assertEqual(emule.episode_range("49-51, 60"), {49, 50, 51, 60})


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.queue, self.incoming = root / "galego" / emule.QUEUE, root / "emule" / "incoming"
        self.queue.parent.mkdir(parents=True)
        self.incoming.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def entry(self, series, name, size, target):
        return {"series": series, "name": name, "size": size, "target": target}

    def test_finished_files_are_hardlinked_and_completed_series_reported(self):
        (self.incoming / "gt01.mkv").write_bytes(b"12345")
        (self.incoming / "db02.mkv").write_bytes(b"12")  # still being written: wrong size
        entries = {"A": self.entry("Dragon Ball GT", "gt01.mkv", 5, "GT/Season 01/GT - S01E01.mkv"),
                   "B": self.entry("Dragon Ball", "db02.mkv", 5, "DB/Season 01/DB - S01E02.mkv")}
        filed, completed = emule.sync(self.queue, entries, self.incoming)
        self.assertEqual((filed, completed), (1, ["Dragon Ball GT"]))
        target = self.queue.parent / "GT/Season 01/GT - S01E01.mkv"
        self.assertEqual(target.stat().st_ino, (self.incoming / "gt01.mkv").stat().st_ino)
        self.assertTrue(entries["A"]["done"])
        self.assertFalse(entries["B"].get("done"))
        # Nothing new: no second report.
        self.assertEqual(emule.sync(self.queue, entries, self.incoming), (0, []))

    def test_status_lists_unfinished_series(self):
        entries = {"A": {**self.entry("Dragon Ball", "a", 1, "a"), "done": True},
                   "B": self.entry("Dragon Ball", "b", 1, "b"),
                   "C": {**self.entry("Dragon Ball GT", "c", 1, "c"), "done": True}}
        self.assertEqual(emule.status(entries), ["Dragon Ball: 1 of 2 (eMule)"])

    def test_status_by_hand_prints_what_it_sends(self):
        import io, json
        from contextlib import redirect_stdout
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as galego:
            queue = Path(galego) / emule.QUEUE
            sent = []
            for entries, printed in (({"A": {"series": "Dragon Ball", "done": True}, "B": {"series": "Dragon Ball"}},
                                       "Dragon Ball: 1 of 2 (eMule)\n"),
                                      ({"A": {"series": "Dragon Ball", "done": True}}, "Every queued episode is filed.\n")):
                queue.write_text(json.dumps(entries))
                out = io.StringIO()
                with patch.object(emule.archive, "load_env", return_value={"GALEGO_DIR": galego}), \
                        patch.object(emule.archive, "notify", lambda env, text: sent.append(text)), \
                        patch("sys.argv", ["emule-import.py", "--status"]), redirect_stdout(out):
                    emule.main()
                self.assertEqual(out.getvalue(), printed)
        self.assertEqual(sent, ["Dragon Ball: 1 of 2 (eMule)"])


if __name__ == "__main__":
    unittest.main()
