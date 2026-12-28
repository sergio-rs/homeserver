"""scripts/debrid-move.py: the library's TorBox torrents go to the new account before the key changes."""
import io
import json
import os
import runpy
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path

move = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/debrid-move.py"))


def torrent(name, hash):
    return {"id": 1, "name": name, "hash": hash, "added": 0, "size": 1, "ready": True}


def answers(*replies):
    """A urlopen that gives each reply in turn: a dict is a success, (code, body, headers) an HTTP error."""
    replies, asked = list(replies), []

    def send(request, timeout):
        asked.append(request)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, dict):
            return io.BytesIO(json.dumps(reply).encode())
        headers = Message()
        for key, value in reply[2].items():
            headers[key] = value
        raise urllib.error.HTTPError(request.full_url, reply[0], "", headers, io.BytesIO(json.dumps(reply[1]).encode()))
    return send, asked


class PlanTests(unittest.TestCase):
    def test_only_what_the_library_or_a_queue_uses_and_where_each_one_stands(self):
        torbox = [torrent("Pack", "AA"), torrent("Pack", "aa"), torrent("Unused", "BB"), torrent("Queued", "CC"),
                  torrent("Moved", "DD"), torrent("On RD", "EE"), torrent("Gone", "FF"), torrent("1234", "1234"),
                  dict(torrent("Dead", "99"), ready=False)]
        found = move["plan"](torbox, dict.fromkeys(["Pack", "Moved", "On RD", "Gone", "Dead", "Named by Decypharr"], {"e1.mkv"}), {"cc"},
                             {"1234": {"Named by Decypharr"}}, {}, there={"dd"}, cached={"aa", "bb", "cc", "dd", "1234"},
                             elsewhere={"ee", "aa"})
        self.assertEqual({k: [t["hash"] for t in v] for k, v in found.items()},
                         {"there": ["DD"], "move": ["AA", "CC", "1234"], "elsewhere": ["EE"], "missing": ["FF"], "broken": ["99"]})


    def test_a_folder_named_unlike_its_torrent_is_found_by_its_files(self):
        """A pack TorBox calls by one episode's name, in a folder with the release's name."""
        torbox = [dict(torrent("Bleach.S14E04", "AA"), files={"s14e04.mkv", "s14e16.mkv"}),
                  dict(torrent("Unused", "BB"), files={"other.mkv"}), dict(torrent("Same file", "CC"), files={"e1.mkv"}),
                  dict(torrent("Pack", "DD"), files={"e1.mkv"})]
        found = move["plan"](torbox, {"BLEACH S14 [1080p]": {"s14e16.mkv"}, "Pack": {"e1.mkv"}}, set(), {}, {}, set(),
                             {"aa", "bb", "cc", "dd"}, set())
        self.assertEqual([t["hash"] for t in found["move"]], ["AA", "DD"])


class AddTests(unittest.TestCase):
    def add(self, *replies):
        send, self.asked = answers(*replies)
        self.waits = []
        return move["add"](torrent("A & B", "AB12"), "key", send=send, sleep=self.waits.append)

    def test_it_asks_only_for_cached_torrents(self):
        self.assertTrue(self.add({"success": True}))
        body = self.asked[0].data.decode()
        self.assertIn("magnet:?xt=urn:btih:ab12&dn=A%20%26%20B", body)
        self.assertRegex(body, r'name="add_only_if_cached"\r\n\r\ntrue')

    def test_one_already_there_counts_and_one_not_cached_does_not(self):
        self.assertTrue(self.add((400, {"error": "DUPLICATE_ITEM"}, {})))
        self.assertFalse(self.add((400, {"error": "DOWNLOAD_NOT_CACHED"}, {})))

    def test_it_waits_as_long_as_torbox_says(self):
        self.assertTrue(self.add((429, {"error": "RATE_LIMIT_EXCEEDED"}, {"Retry-After": "7"}), {"success": True}))
        self.assertEqual(self.waits, [7])

    def test_a_wait_too_long_stops_instead_of_asking_again_early(self):
        with self.assertRaises(move["Stop"]):
            self.add((429, {"error": "RATE_LIMIT_EXCEEDED"}, {"Retry-After": "3600"}))

    def test_no_answer_is_tried_again(self):
        self.assertTrue(self.add(TimeoutError(), {"success": True}))

    def test_a_limit_of_the_plan_or_a_refused_key_stops_everything(self):
        for reply in ((400, {"error": "MONTHLY_LIMIT"}, {}), (429, {"error": "COOLDOWN_LIMIT"}, {}), (403, {}, {})):
            with self.assertRaises(move["Stop"]):
                self.add(reply)


class LookTests(unittest.TestCase):
    def test_the_files_each_mount_folder_gives_the_library(self):
        with tempfile.TemporaryDirectory() as library:
            for name, target in (("a", "/srv/debrid/__all__/Pack/S01/e1.mkv"), ("b", "/srv/debrid/__all__/Pack/e2.mkv"),
                                 ("c", "/elsewhere/x.mkv")):
                os.symlink(target, f"{library}/{name}")
            self.assertEqual(move["links"](library, "/srv/debrid"), {"Pack": {"e1.mkv", "e2.mkv"}})

            def refuse(path):
                raise PermissionError(path)
            with self.assertRaises(PermissionError):
                move["links"](library, "/srv/debrid", readlink=refuse)

    def test_a_library_that_cannot_be_read_stops_the_move(self):
        with self.assertRaises(OSError):
            move["links"]("/nowhere/library", "/srv/debrid")

    def test_a_real_debrid_copy_counts_only_with_every_linked_file(self):
        info = {"files": [{"path": "/S01/e1.mkv", "selected": 1}, {"path": "/S01/e2.mkv", "selected": 0}]}
        self.assertTrue(move["covers"](info, {"e1.mkv"}))
        self.assertFalse(move["covers"](info, {"e1.mkv", "e2.mkv"}))

    def test_only_finished_torrents_count_as_ready(self):
        self.assertEqual(move["ready"]([torrent("A", "AA"), dict(torrent("B", "BB"), ready=False)]), {"aa"})


class AccountTests(unittest.TestCase):
    def test_an_account_without_a_plan_running_is_refused(self):
        for user in ({"plan": 0, "premium_expires_at": "2099-01-01T00:00:00Z"}, {"plan": 1, "premium_expires_at": None},
                     {"plan": 1, "premium_expires_at": "2026-01-01T00:00:00Z"}):
            glob = move["account"].__globals__
            before, glob["request"] = glob["request"], lambda *a, user=user: {"data": user}
            self.addCleanup(glob.__setitem__, "request", before)
            with self.assertRaises(SystemExit):
                move["account"]("key")


if __name__ == "__main__":
    unittest.main()
